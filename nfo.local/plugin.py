"""nfo.local —— 把本地 .nfo 当作一路只读的刮削来源.

设计要点 (与 README 一致):

* 只读: 不写回 nfo, 不改动视频旁边的任何文件;
* 只本机: 零网络请求, 连通性检测报 NO_HTTP_UPSTREAM, 网络检测页不会误报红叉;
* 未找到返回 ``None``: 这是「本源没有这条」, 不是失败, 其它来源照常继续;
* 字段可以按需清空: 拿不到的值不返回, 交给在线来源补齐.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

from pydantic import BaseModel

from amane.plugin import (
    ConnectivityOutcome,
    FetchOptions,
    FilmActor,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SkipReason,
    SourceCapability,
    SourceDescriptor,
)

from .config import NfoLocalConfig
from .images import LocalImageServer, find_cd_siblings, find_images
from .locator import NfoLocator, clean_title, http_url, id_from_url, is_number_like
from .nfo_parser import NfoData, decode_nfo, parse_nfo

_LOG = logging.getLogger("amane.plugin.nfo_local")

#: 本源能填的字段; 声明后「字段优先级」里只会给出这些项.
_METADATA_FIELDS = frozenset(
    {
        "title",
        "plot",
        "actors",
        "directors",
        "tags",
        "series",
        "release",
        "runtime",
        "studio",
        "publisher",
        "poster_urls",
        "thumb_urls",
        "trailer_urls",
        "score",
        "extrafanart",
    }
)

_CACHE_LIMIT = 512


class NfoLocalProvider(FilmSourceProvider):
    def __init__(self, config: NfoLocalConfig) -> None:
        self._config = config
        self._encodings = config.encodings()
        self._extra_filters = config.extra_filters()
        self._cache: dict[str, tuple[int, int, NfoData | None]] = {}
        # 根目录号索引: 详情页重刮没有 file_path, 只能按番号找; 索引避免每篇都全盘扫.
        self._index: dict[str, tuple[float, dict[str, Path]]] = {}
        self._index_lock = threading.Lock()
        # 本地图片服务: 惰性启动, 只监听 127.0.0.1.
        self._image_server_instance: LocalImageServer | None = None
        self._image_lock = threading.Lock()

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        prepared = await asyncio.to_thread(self._prepare, query.file_path, query.number)
        if prepared is None:
            return None
        data, images = prepared
        return self._to_metadata(data, query, images)

    async def check_connectivity(self) -> ConnectivityOutcome | None:
        """本源不经 HTTP, 与内置 r18dev 一样在检测页标记为跳过."""
        return ConnectivityOutcome.skipped(SkipReason.NO_HTTP_UPSTREAM, detail="local filesystem")

    # ---- 阻塞部分: 调用方经 asyncio.to_thread 提交 ----

    def _prepare(self, file_path: str | None, number: str) -> tuple[NfoData, dict[str, list[str]]] | None:
        path = self._locate(file_path, number)
        if path is None:
            return None
        # 命中要留痕: 任务日志里没有这一行就说明没找到 nfo, 排查时不用猜.
        _LOG.info("nfo matched %s for %s", path.name, number)
        data = self._load(path)
        if data is None:
            return None
        return data, self._local_image_urls(path, file_path)

    def _local_image_urls(self, nfo_path: Path, file_path: str | None) -> dict[str, list[str]]:
        """把 nfo 同目录的本地图片映射成本机 http 地址, 交给 Amane 下载入库.

        Amane 的 ``ResourceStore`` 只接受 http(s), 所以这里起一个只监听 127.0.0.1 的临时服务.
        图片下载后落在 ``data/resources``, 显示时走的是本地副本.
        """
        if not self._config.serve_local_images:
            return {}
        stems: list[str] = []
        if file_path:
            stems.append(Path(file_path).stem)
        if nfo_path.stem not in stems:
            stems.append(nfo_path.stem)
        found = find_images(nfo_path.parent, stems, max_extrafanart=self._config.image_max_extrafanart)
        server = self._image_server()
        if server is None:
            return {}
        out: dict[str, list[str]] = {}
        for key in ("poster", "thumb", "fanart"):
            value = found.get(key)
            if isinstance(value, Path):
                url = server.url_for(value)
                if url:
                    out[key] = [url]
        extra: list[str] = []
        for item in found.get("extrafanart") or []:
            if isinstance(item, Path):
                url = server.url_for(item)
                if url:
                    extra.append(url)
        # Amane 没有独立的 fanart 字段 (整理时 fanart 由 thumb 重写), 所以本地背景图并入 extrafanart.
        for item in out.pop("fanart", []):
            if item not in extra:
                extra.append(item)
        # 多 CD 的兄弟分集图片也并进来: 它们在 Amane 里属于同一条元数据.
        if self._config.merge_cd_images:
            for stem in stems:
                for sibling in find_cd_siblings(nfo_path.parent, stem):
                    url = server.url_for(sibling)
                    if url and url not in extra:
                        extra.append(url)
        if extra:
            out["extrafanart"] = extra
        return out

    def _image_server(self) -> LocalImageServer | None:
        if not self._config.serve_local_images:
            return None
        with self._image_lock:
            if self._image_server_instance is None:
                self._image_server_instance = LocalImageServer(self._config.image_server_port)
            return self._image_server_instance

    def _locate(self, file_path: str | None, number: str) -> Path | None:
        locator = NfoLocator(
            patterns=self._config.patterns(),
            roots=self._config.roots(),
            allowed=self._config.allowed(),
            depth=self._config.root_search_depth,
            max_dirs=self._config.max_dirs_per_lookup,
            match_number_prefix=self._config.match_number_prefix,
            unique_in_dir=self._config.unique_nfo_in_dir,
            index_provider=self._root_index,
        )
        try:
            return locator.find(file_path, number)
        except Exception as exc:  # noqa: BLE001 - 查找失败不能拖累其它来源
            _LOG.warning("nfo lookup failed: %s", exc)
            return None

    def _root_index(self, root: Path, locator: NfoLocator) -> dict[str, Path]:
        """根目录号索引; 在 TTL 内复用, 避免同一轮批量重刮反复扫盘."""
        key = str(root)
        ttl = self._config.index_ttl_seconds
        cached = self._index.get(key)
        if cached is not None and ttl > 0:
            built_at, index = cached
            if time.monotonic() - built_at < ttl:
                return index
        if ttl <= 0:
            return locator.build_index(root)
        # 批量重刮会并发进来: 同一个根目录只扫一次, 云盘路径尤其不能让多条任务各扫一遍.
        with self._index_lock:
            cached = self._index.get(key)
            if cached is not None and time.monotonic() - cached[0] < ttl:
                return cached[1]
            started = time.monotonic()
            index = locator.build_index(root)
            self._index[key] = (time.monotonic(), index)
            _LOG.info("nfo index built for %s: %d entries in %.1fs", root, len(index), time.monotonic() - started)
            return index

    def _load(self, path: Path) -> NfoData | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        key = str(path)
        cached = self._cache.get(key)
        if cached is not None and self._config.cache_ttl_seconds > 0:
            if cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                return cached[2]
        try:
            raw = path.read_bytes()
        except OSError as exc:
            _LOG.warning("nfo unreadable %s: %s", path, exc)
            return None
        content = decode_nfo(raw, self._encodings)
        if content is None:
            _LOG.warning("nfo decode failed %s (tried %s)", path, self._encodings)
            return None
        data = parse_nfo(
            content,
            drop_technical_tags=self._config.drop_technical_tags,
            extra_tag_filter=self._extra_filters,
            plot_max_chars=self._config.plot_max_chars,
            drop_number_prefix_tags=self._config.drop_number_prefix_tags,
        )
        if data is None:
            _LOG.warning("nfo has no usable field: %s", path)
        self._remember(key, stat.st_mtime_ns, stat.st_size, data)
        return data

    def _remember(self, key: str, mtime: int, size: int, data: NfoData | None) -> None:
        if self._config.cache_ttl_seconds <= 0:
            return
        if len(self._cache) >= _CACHE_LIMIT:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (mtime, size, data)

    # ---- 映射 ----

    def _to_metadata(
        self,
        data: NfoData,
        query: SearchQuery,
        images: dict[str, list[str]] | None = None,
    ) -> MediaMetadata:
        number = (query.number or "").strip()
        label = data.number or number
        title = self._pick_title(data, label, number)

        plot = data.plot
        if not plot and self._config.use_original_plot_as_fallback:
            plot = data.original_plot

        local = images or {}
        remote_poster = http_url(data.poster) if self._config.use_image_urls else None
        remote_thumb = http_url(data.thumb) if self._config.use_image_urls else None
        remote_trailer = http_url(data.trailer) if self._config.use_image_urls else None

        local_poster = local.get("poster", [])
        # 只有海报没有缩略图时拿海报顶: 卡片位置总比空白好, 且海报比缩略图清晰.
        local_thumb = local.get("thumb", []) or local_poster
        poster_urls = self._merge(local_poster, remote_poster)
        thumb_urls = self._merge(local_thumb, remote_thumb)
        trailer_urls = [remote_trailer] if remote_trailer else []

        external_id, source_url = self._external(data, label, number)

        return MediaMetadata(
            number=number,
            title=title,
            actors=[
                FilmActor(name=name, gender=self._config.actor_gender)  # type: ignore[arg-type]
                for name in data.actors
                if name
            ],
            studio=data.studio,
            publisher=data.publisher,
            release=data.release,
            runtime=data.runtime,
            tags=self._drop_org_tags(data.tags, data),
            series=data.series,
            plot=plot,
            poster_urls=poster_urls,
            thumb_urls=thumb_urls,
            trailer_urls=trailer_urls,
            extrafanart=list(local.get("extrafanart", [])),
            score=data.score,
            external_id=external_id,
            source_url=source_url,
            directors=list(data.directors),
        )

    def _merge(self, local: list[str], remote: str | None) -> list[str]:
        """本地图片与 nfo 里的图片地址合成候选表; 顺序就是 Amane 的下载尝试顺序."""
        candidates = list(local)
        if remote:
            if self._config.prefer_local_images:
                candidates.append(remote)
            else:
                candidates.insert(0, remote)
        return candidates

    def _pick_title(self, data: NfoData, label: str, number: str) -> str | None:
        """挑一个真正有信息量的标题.

        实测 MDCx 写出的 nfo 里 ``<title>`` 常常就是番号本身 (站点标题没抓到), 真正的片名在
        ``<originaltitle>``. 直接拿 ``<title>`` 会在字段链首位顶掉在线来源的正常标题.
        """
        candidates: list[str] = []
        if self._config.prefer_original_title:
            candidates += [data.original_title or "", data.title or ""]
        else:
            candidates.append(data.title or "")
            if self._config.use_original_title_as_fallback:
                candidates.append(data.original_title or "")
        for raw in candidates:
            if not raw:
                continue
            if is_number_like(raw, label) or is_number_like(raw, number):
                continue
            cleaned = clean_title(raw, label) if self._config.strip_number_prefix else raw.strip()
            if cleaned and not is_number_like(cleaned, number):
                return cleaned
        return None

    @staticmethod
    def _drop_org_tags(tags: list[str], data: NfoData) -> list[str]:
        """标签里重复出现的片商名 (如 FC2) 是噪音, 片商字段已经表达过了."""
        names = {name.casefold() for name in (data.studio, data.publisher) if name}
        if not names:
            return list(tags)
        return [tag for tag in tags if tag.casefold() not in names]

    def _external(self, data: NfoData, label: str, number: str) -> tuple[str | None, str | None]:
        order = self._config.external_id_order()
        candidates = [*order, *[name for name in data.external_ids if name not in order]]
        for name in candidates:
            raw = data.external_ids.get(name)
            if not raw:
                continue
            # ``<javdbsearchid>`` 之类只是把番号再写一遍, 当 external_id 没有意义.
            if is_number_like(raw, label) or is_number_like(raw, number):
                continue
            url = http_url(raw)
            if url is not None:
                return id_from_url(url), url
            return raw, None
        return None, None


class Plugin(FilmSourcePlugin):
    config_model = NfoLocalConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="nfo.local",
            name="本地 NFO",
            version="1.1.1",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            metadata_fields=_METADATA_FIELDS,
            urls=(),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        if not isinstance(config, NfoLocalConfig):
            raise TypeError(f"unexpected config type {type(config).__name__}")
        return NfoLocalProvider(config)
