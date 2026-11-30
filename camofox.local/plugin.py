"""camofox.local —— 经 camofox-browser 容器 (Camoufox 反检测浏览器) 渲染网页的刮削来源.

工作原理:

* amane 通过 HTTP 调用同机的 camofox-browser 容器 (默认 http://127.0.0.1:9377);
* camofox 按 userId 隔离会话, amane 专用一个会话 (cookie 自动保留, 可养登录态);
* 流程: 建标签打开搜索页 → 等渲染 → evaluate 取 outerHTML → 解析出详情页链接
  → 同一标签导航到详情页 → 再取 HTML → 解析 MediaMetadata → 关标签;
* 解析用 parsel (宿主自带), 页面结构基于 javdb;
* 未命中返回 None (本源没有这条, 不是失败); camofox 或网络故障抛 SourceError.
"""

from __future__ import annotations

import json
import logging
import re
import time
from urllib.parse import quote_plus, urljoin

from parsel import Selector
from pydantic import BaseModel

from amane.plugin import (
    ConnectivityOutcome,
    FailureReason,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SkipReason,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    film_actors,
)

from .config import CamofoxConfig

_LOG = logging.getLogger("amane.plugin.camofox_local")

_METADATA_FIELDS = frozenset(
    {
        "title",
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
        "score",
    }
)

_CACHE_LIMIT = 256


def _norm_number(value: str | None) -> str:
    """番号归一化: 只留字母数字, 大小写与连字符无关 (ABF-395 == abf395)."""
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _text(parts) -> str:
    return " ".join(t.strip() for t in parts if t and t.strip())


def parse_cookies(text: str) -> list[dict]:
    """解析用户粘贴的 cookie, 支持 JSON 数组 (Playwright 格式) 与 Netscape cookie.txt.

    返回 camofox ``POST /sessions/:userId/cookies`` 要求的对象数组:
    ``name`` / ``value`` / ``domain`` 必填, 其余字段尽力保留.
    """
    raw = (text or "").strip()
    if not raw:
        return []
    # ① JSON 数组
    if raw.startswith("["):
        try:
            items = json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"cookie JSON 解析失败: {exc}") from exc
        if not isinstance(items, list):
            raise ValueError("cookie JSON 必须是数组")
        out = []
        for item in items:
            if not isinstance(item, dict) or not item.get("name") or "value" not in item:
                continue
            cookie = {"name": item["name"], "value": item["value"], "domain": item.get("domain", "")}
            for key in ("path", "expires", "httpOnly", "secure", "sameSite"):
                if item.get(key) is not None:
                    cookie[key] = item[key]
            if cookie["domain"]:
                cookie.setdefault("path", "/")  # Playwright addCookies 要求 domain/path 成对出现
                out.append(cookie)
        return out
    # ② Netscape cookie.txt: domain  flag  path  secure  expiry  name  value
    out = []
    for line in raw.splitlines():
        http_only = line.startswith("#HttpOnly_")
        if line.startswith("#") and not http_only:
            continue
        if http_only:
            line = line[len("#HttpOnly_"):]
        parts = line.split("\t")
        if len(parts) != 7:
            parts = line.split()
            if len(parts) != 7:
                continue
        domain, _flag, path, secure, expiry, name, value = (p.strip() for p in parts)
        if not name or not domain:
            continue
        cookie = {"name": name, "value": value, "domain": domain, "path": path or "/"}
        if secure.lower() == "true":
            cookie["secure"] = True
        if http_only:
            cookie["httpOnly"] = True
        try:
            cookie["expires"] = float(expiry)
        except ValueError:
            pass
        out.append(cookie)
    return out


class CamofoxClient:
    """camofox-browser HTTP API 的薄封装, 全部走宿主的 WebClient (计入任务 HTTP 记录)."""

    def __init__(self, web_client, config: CamofoxConfig) -> None:
        self._web = web_client
        self._base = config.camofox_url.rstrip("/")
        self._user = config.browser_user_id
        self._api_timeout = config.api_timeout
        self._render_wait_ms = config.render_wait_ms

    async def _call(
        self, method: str, path: str, payload: dict | None = None, *, headers: dict[str, str] | None = None
    ) -> dict:
        response = await self._web.request(
            method,
            self._base + path,
            json=payload,
            headers=headers,
            use_proxy=False,  # 本机服务, 不走代理
            timeout=self._api_timeout,
            max_attempts=1,  # 建标签/导航不可盲目重试, 重试由刮削层负责
        )
        try:
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            raise SourceError(
                FailureReason.NETWORK, detail=f"camofox 响应不是 JSON: {response.status_code}"
            ) from exc
        return data

    async def create_tab(self, url: str) -> str:
        data = await self._call(
            "POST", "/tabs", {"userId": self._user, "sessionKey": self._user, "url": url}
        )
        tab_id = data.get("tabId")
        if not tab_id:
            raise SourceError(FailureReason.NETWORK, detail=f"camofox 建标签失败: {data}")
        return tab_id

    async def navigate(self, tab_id: str, url: str) -> None:
        data = await self._call("POST", f"/tabs/{tab_id}/navigate", {"userId": self._user, "url": url})
        if data.get("error"):
            raise SourceError(FailureReason.NETWORK, detail=f"camofox 导航失败: {data.get('error')}")

    async def html(self, tab_id: str) -> str:
        # wait 尽力而为: 挑战页/慢站不因 wait 超时中断流程
        try:
            await self._call("POST", f"/tabs/{tab_id}/wait", {"userId": self._user, "timeoutMs": self._render_wait_ms})
        except Exception as exc:  # noqa: BLE001
            _LOG.debug("camofox wait skipped: %s", exc)
        data = await self._call(
            "POST", f"/tabs/{tab_id}/evaluate", {"userId": self._user, "expression": "document.documentElement.outerHTML"}
        )
        result = data.get("result")
        if not isinstance(result, str) or not result:
            raise SourceError(FailureReason.NETWORK, detail="camofox evaluate 未返回页面 HTML")
        return result

    async def import_cookies(self, cookies: list[dict], api_key: str) -> dict:
        """向 camofox 会话注入登录 cookie; 生产环境要求 Bearer CAMOFOX_API_KEY."""
        # Playwright addCookies 要求 domain/path 成对出现或提供 url; 缺 path 的统一补 "/"
        normalized = [dict(c, path=c.get("path") or "/") for c in cookies]
        data = await self._call(
            "POST",
            f"/sessions/{quote_plus(self._user)}/cookies",
            {"cookies": normalized[:500]},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if not data.get("ok"):
            raise SourceError(FailureReason.NETWORK, detail=f"camofox cookie 导入失败: {data}")
        return data

    async def close_tab(self, tab_id: str) -> None:
        try:
            await self._call("DELETE", f"/tabs/{tab_id}?userId={quote_plus(self._user)}")
        except Exception as exc:  # noqa: BLE001  关标签失败不影响结果, 会由 camofox 空闲回收
            _LOG.debug("camofox close_tab ignored: %s", exc)


class CamofoxProvider(FilmSourceProvider):
    def __init__(self, context: PluginContext, config: CamofoxConfig) -> None:
        self._config = config
        self._client = CamofoxClient(context.web_client, config)
        self._cache: dict[str, tuple[float, MediaMetadata]] = {}
        self._cookies: list[dict] = []
        self._cookies_error: str | None = None
        try:
            self._cookies = parse_cookies(config.cookies)
        except ValueError as exc:
            self._cookies_error = str(exc)
        self._cookies_imported = False

    async def _ensure_cookies(self) -> None:
        """首次刮削前一次性导入登录 cookie; 失败只记日志, 不阻塞刮削 (公开页面仍可抓)."""
        if self._cookies_imported or not self._cookies:
            return
        self._cookies_imported = True  # 无论成败都不重复尝试
        if not self._config.camofox_api_key:
            _LOG.warning("camofox.local: 已配置 cookie 但未填 camofox API 密钥, 跳过导入")
            return
        try:
            data = await self._client.import_cookies(self._cookies, self._config.camofox_api_key)
            _LOG.info("camofox.local: cookie 导入成功 (%s 条)", data.get("count"))
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("camofox.local: cookie 导入失败 (不影响公开页刮削): %s", exc)

    async def fetch(self, query: SearchQuery, options=None) -> MediaMetadata | None:
        number = (query.number or "").strip()
        if not number:
            return None
        key = _norm_number(number)
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        if self._cookies_error:
            _LOG.warning("camofox.local: cookie 配置无效, 已忽略: %s", self._cookies_error)
            self._cookies_error = None
        await self._ensure_cookies()

        tab_id = None
        try:
            tab_id = await self._client.create_tab(self._search_url(number))
            html = await self._client.html(tab_id)
            detail_href = self._pick_detail(html, key)
            if detail_href is None:
                return None  # 搜索无命中, 或登录墙 (见 _pick_detail 日志)
            detail_url = urljoin(self._config.base_url + "/", detail_href)
            await self._client.navigate(tab_id, detail_url)
            html = await self._client.html(tab_id)
            meta = self._parse_detail(html, number, detail_url)
            if meta is None:
                return None
            self._cache_put(key, meta)
            return meta
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001  camofox 不可达等传输层故障
            raise SourceError(FailureReason.NETWORK, detail=f"camofox 调用失败: {exc}") from exc
        finally:
            if tab_id:
                await self._client.close_tab(tab_id)

    async def check_connectivity(self):
        """探测 camofox 服务自身; 站点连通性由 /network/check 负责."""
        try:
            response = await self._client._call("GET", "/")
        except Exception as exc:  # noqa: BLE001
            return ConnectivityOutcome.skipped(SkipReason.NO_HTTP_UPSTREAM, detail=f"camofox 不可达: {exc}")
        if response.get("ok"):
            return ConnectivityOutcome.ok(self._config.camofox_url, 200)
        return ConnectivityOutcome.skipped(SkipReason.NO_HTTP_UPSTREAM, detail=f"camofox 异常应答: {response}")

    # ---- URL ----

    def _search_url(self, number: str) -> str:
        return f"{self._config.base_url.rstrip('/')}/search?q={quote_plus(number)}&f=all"

    # ---- 搜索结果 ----

    def _pick_detail(self, html: str, wanted: str) -> str | None:
        sel = Selector(text=html)
        candidates: list[tuple[str, str]] = []
        for node in sel.xpath('//a[starts-with(@href, "/v/")]'):
            href = node.xpath("@href").get() or ""
            text = _text(node.xpath(".//text()").getall())
            candidates.append((href, _norm_number(text)))
        exact = next((h for h, t in candidates if t and t == wanted), None)
        if exact:
            return exact
        if candidates:
            _LOG.info("camofox.local: 番号 %s 无精确匹配, 取首个候选 %s", wanted, candidates[0][0])
            return candidates[0][0]
        body_text = _text(sel.xpath("//body//text()").getall())
        if re.search(r"sign in|log in|登录", body_text[:3000], re.IGNORECASE):
            _LOG.warning("camofox.local: javdb 返回登录墙, 需要在浏览器会话 %s 中养登录态", self._config.browser_user_id)
        return None

    # ---- 详情页 ----

    def _parse_detail(self, html: str, number: str, detail_url: str) -> MediaMetadata | None:
        sel = Selector(text=html)

        page_number = _text(sel.xpath('//h2[contains(@class,"title")]//strong[not(contains(@class,"current-title"))]/text()').getall())
        title = _text(sel.xpath('//h2[contains(@class,"title")]//strong[contains(@class,"current-title")]/text()').getall())
        if not title and not page_number:
            _LOG.warning("camofox.local: 详情页解析失败 (可能被反爬页拦截): %s", detail_url)
            return None

        blocks: dict[str, object] = {}
        for blk in sel.xpath('//div[contains(@class,"panel-block")]'):
            label = _text(blk.xpath("./strong//text()").getall()).rstrip(":").strip()
            if label and label not in blocks:
                blocks[label] = blk

        def block_text(label: str) -> str:
            node = blocks.get(label)
            return _text(node.xpath('./span[contains(@class,"value")]//text()').getall()) if node is not None else ""

        runtime = None
        m = re.search(r"(\d+)\s*minute", block_text("Duration"))
        if m:
            runtime = int(m.group(1))
        score = None
        m = re.search(r"(\d+(?:\.\d+)?)", block_text("Rating"))
        if m:
            try:
                score = float(m.group(1))
            except ValueError:
                pass

        tags: list[str] = []
        tags_node = blocks.get("Tags")
        if tags_node is not None:
            tags = [t.strip() for t in tags_node.xpath('./span[contains(@class,"value")]/a/text()').getall() if t.strip()]

        actor_names: list[str] = []
        actor_gender = "female"
        actors_node = blocks.get("Actor(s)") or blocks.get("Actors")
        if actors_node is not None:
            for node in actors_node.xpath('.//a[contains(@class,"actor-")]'):
                name = (node.xpath("text()").get() or "").strip()
                if name:
                    actor_names.append(name)
                    cls = node.xpath("@class").get() or ""
                    if "actor-male" in cls:
                        actor_gender = "male"

        directors = []
        director_node = blocks.get("Director")
        if director_node is not None:
            directors = [t.strip() for t in director_node.xpath('./span[contains(@class,"value")]//text()').getall() if t.strip()]

        cover = sel.xpath('//img[contains(@class,"video-cover")]/@src').get()
        thumbs: list[str] = []
        seen: set[str] = set()
        for src in sel.xpath('//div[contains(@class,"tile-item")]//img/@src').getall():
            if src and src.startswith("http") and src not in seen:
                seen.add(src)
                thumbs.append(src)
        thumbs = thumbs[:20]

        external_id = detail_url.rstrip("/").rsplit("/", 1)[-1] or None

        return MediaMetadata(
            number=page_number or number,
            title=title or None,
            actors=film_actors(actor_names, gender=actor_gender),
            studio=block_text("Maker") or None,
            publisher=block_text("Publisher") or None,
            release=block_text("Released Date") or None,
            runtime=runtime,
            tags=tags,
            series=block_text("Series") or None,
            directors=directors,
            poster_urls=[cover] if cover else [],
            thumb_urls=thumbs,
            score=score,
            external_id=external_id,
            source_url=detail_url,
        )

    # ---- 缓存 ----

    def _cache_get(self, key: str) -> MediaMetadata | None:
        if self._config.cache_ttl_seconds <= 0:
            return None
        entry = self._cache.get(key)
        if entry is None:
            return None
        ts, meta = entry
        if time.monotonic() - ts > self._config.cache_ttl_seconds:
            self._cache.pop(key, None)
            return None
        return meta

    def _cache_put(self, key: str, meta: MediaMetadata) -> None:
        if self._config.cache_ttl_seconds <= 0:
            return
        if len(self._cache) >= _CACHE_LIMIT:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (time.monotonic(), meta)


class Plugin(FilmSourcePlugin):
    config_model = CamofoxConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="camofox.local",
            name="Camofox 浏览器渲染",
            version="1.0.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored", "uncensored", "chinese", "western", "fc2", "amateur"}),
            metadata_fields=_METADATA_FIELDS,
            urls=("https://javdb.com",),
            rate_limit=1.0,
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        if not isinstance(config, CamofoxConfig):
            raise TypeError(f"unexpected config type {type(config).__name__}")
        return CamofoxProvider(context, config)
