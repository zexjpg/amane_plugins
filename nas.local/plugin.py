"""本机文件播放源.

把条目已索引的本机视频文件直接作为播放流交给主机: 主机负责校验路径属于该条目、
以 ``Accept-Ranges`` 输出正文, 并在客户端断开后停止读取. 本插件不做转码, 因此
浏览器无法解码的格式 (avi / wmv / rmvb / ts / mkv 等) 会被列为不可播并说明原因.

字幕: 同目录 (含 ``Subs`` / ``字幕`` 等子目录) 里的 ``.vtt`` / ``.srt`` / ``.ass`` /
``.ssa`` 都会作为字幕轨道列出, srt 与 ass/ssa 由本插件转成 WebVTT —— 主机只接受
WebVTT, 也不读本机字幕文件. 文件名带语言标签 (``xxx.chs.srt``) 也能匹配; 与视频同名
不上的字幕按文件名一并列出, 交给播放器的字幕菜单手动选择. 首条轨道默认开启.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

try:  # 打包版同样提供这两个入口, 优先用作者 SDK 路径
    from amane.plugin import (  # type: ignore[import-not-found]
        EmptyPluginConfig,
        FilePlaybackTarget,
        PlaybackMediaFile,
        PlaybackOffer,
        PlaybackPlugin,
        PlaybackProvider,
        PlaybackQuery,
        PluginContext,
        SourceCapability,
        SourceDescriptor,
        SubtitleTrack,
    )
except ImportError:  # pragma: no cover
    from amane.plugins.api import (  # type: ignore[no-redef]
        EmptyPluginConfig,
        FilePlaybackTarget,
        PlaybackMediaFile,
        PlaybackOffer,
        PlaybackPlugin,
        PlaybackProvider,
        PlaybackQuery,
        PluginContext,
        SubtitleTrack,
    )
    from amane.plugins.models import (  # type: ignore[no-redef]
        SourceCapability,
        SourceDescriptor,
    )

from .subtitles import discover, to_vtt  # noqa: E402

SOURCE_ID = "nas.local"
VERSION = "0.2.0"

#: 浏览器可直接解码的容器. 其余格式一律标为不可播, 避免点了只有声音或黑屏.
CONTENT_TYPES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}

#: 主机不解码, 但值得告诉用户为什么不能播.
KNOWN_UNPLAYABLE: dict[str, str] = {
    ".mkv": "浏览器不支持 MKV 容器, 请用本机播放器",
    ".ogv": "浏览器对该容器的支持有限, 请用本机播放器",
    ".avi": "浏览器无法解码 AVI",
    ".wmv": "浏览器无法解码 WMV",
    ".rmvb": "浏览器无法解码 RMVB",
    ".rm": "浏览器无法解码 RM",
    ".flv": "浏览器无法解码 FLV",
    ".ts": "浏览器无法解码 TS",
    ".m2ts": "浏览器无法解码 M2TS",
    ".mts": "浏览器无法解码 M2TS",
    ".mpg": "浏览器无法解码 MPEG",
    ".mpeg": "浏览器无法解码 MPEG",
    ".strm": "STRM 是播放地址指针, 不是视频文件",
    ".iso": "ISO 镜像需要挂载后播放",
}

RESOLVE_TTL_SECONDS = 600.0
_TRACK_ID = re.compile(r"^s(\d+)$")

#: 转换后的字幕正文. 网盘挂载下读一次字幕可能要几百毫秒, 同一份不要反复读.
_SUBTITLE_CACHE: dict[tuple[str, int], str] = {}
_SUBTITLE_CACHE_MAX = 64


def _content_type(path: Path) -> str | None:
    return CONTENT_TYPES.get(path.suffix.casefold())


def _stream_key(file_id: int) -> str:
    """流的标识: 只进路径, 因此用文件 id 而不是文件名."""
    return f"f{file_id}"


def _file_by_key(query: PlaybackQuery, key: str | None) -> PlaybackMediaFile | None:
    if key is None:
        return None
    for item in query.files:
        if _stream_key(item.id) == key:
            return item
    return None


def _pick_file(query: PlaybackQuery) -> PlaybackMediaFile | None:
    """按用户的选择取文件; 没有选择时取第一条浏览器能播的."""
    selected = _file_by_key(query, query.selected_key)
    if selected is not None:
        return selected
    for item in query.files:
        if _content_type(Path(item.path)) is not None:
            return item
    return None


def _probe_file(path_str: str, size_hint: int | None) -> tuple[bool, str | None, tuple[SubtitleTrack, ...]]:
    """探测一条文件流: (文件在不在, 不可播原因, 字幕轨道). 在线程池里执行, 全是阻塞调用."""
    video = Path(path_str)
    try:
        stat = video.stat()
    except OSError:
        return False, "文件不在磁盘上", ()
    if stat.st_size <= 0 or (size_hint is not None and size_hint <= 0):
        return True, "文件为空", ()
    tracks = tuple(
        SubtitleTrack(id=f"s{index}", label=item.label, language=item.language)
        for index, item in enumerate(discover(video))
    )
    return True, None, tracks


def _read_track(path_str: str) -> str | None:
    """读取并转换一条字幕, 带按修改时间的缓存. 在线程池里执行."""
    path = Path(path_str)
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    key = (path_str, stamp)
    cached = _SUBTITLE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        text = to_vtt(path)
    except OSError:
        return None
    if len(_SUBTITLE_CACHE) >= _SUBTITLE_CACHE_MAX:
        _SUBTITLE_CACHE.clear()
    _SUBTITLE_CACHE[key] = text
    return text


class LocalFileProvider(PlaybackProvider):
    """把条目索引到的本机文件逐条列为可播流, 并把同目录字幕挂上去."""

    async def probe(self, query: PlaybackQuery) -> tuple[PlaybackOffer, ...]:
        if not query.files:
            return ()
        offers: list[PlaybackOffer] = []
        for item in query.files:
            path = Path(item.path)
            content_type = _content_type(path)
            if content_type is None:
                offers.append(
                    PlaybackOffer(
                        key=_stream_key(item.id),
                        name=path.name,
                        content_type="video/mp4",
                        seekable=False,
                        unavailable=KNOWN_UNPLAYABLE.get(path.suffix.casefold(), "浏览器无法解码此格式"),
                    )
                )
                continue
            exists, unavailable, tracks = await asyncio.to_thread(_probe_file, item.path, item.size)
            if not exists and unavailable is None:
                unavailable = "文件不在磁盘上"
            offers.append(
                PlaybackOffer(
                    key=_stream_key(item.id),
                    name=path.name,
                    content_type=content_type,
                    seekable=True,
                    unavailable=unavailable,
                    subtitles=tracks if unavailable is None else (),
                )
            )
        return tuple(offers)

    async def resolve(self, query: PlaybackQuery) -> FilePlaybackTarget | None:
        """返回选中那条流对应的本机文件; 没指定时挑第一条可播的."""
        selected = _pick_file(query)
        if selected is None:
            return None
        path = Path(selected.path)
        content_type = _content_type(path) or "video/mp4"
        return FilePlaybackTarget(path=path, content_type=content_type, cache_ttl=RESOLVE_TTL_SECONDS)

    async def subtitle(self, query: PlaybackQuery, track_id: str) -> str | None:
        """按轨道 id 返回转换好的 WebVTT 正文. 轨道顺序与 ``probe`` 时一致."""
        match = _TRACK_ID.match(track_id)
        if match is None:
            return None
        index = int(match.group(1))
        target = _pick_file(query)
        if target is None:
            return None
        tracks = await asyncio.to_thread(discover, Path(target.path))
        if index >= len(tracks):
            return None
        return await asyncio.to_thread(_read_track, str(tracks[index].path))


class Plugin(PlaybackPlugin):
    """本机文件播放源插件."""

    config_model = EmptyPluginConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id=SOURCE_ID,
            name="本机文件",
            version=VERSION,
            api_version="1",
            capabilities=frozenset({SourceCapability.PLAYBACK}),
        )

    def build_playback(self, context: PluginContext, config: EmptyPluginConfig) -> PlaybackProvider:
        return LocalFileProvider()
