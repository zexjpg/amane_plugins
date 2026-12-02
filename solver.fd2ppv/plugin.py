"""fd2ppv.cc —— FC2 作品的第三方元数据源。

站点：https://fd2ppv.cc
路由：详情页 ``/articles/{digits}``，可由 FC2 番号直接拼出，无需搜索。
反爬：详情页在 Cloudflare Managed Challenge 后面；裸 HTTP 客户端会拿到 403
      挑战页。浏览器兜底由**同机 camofox-browser 服务**（Camoufox 反检测
      Firefox + Playwright，HTTP :9377）完成——原实现拉起本机 Chrome，
      在 Armbian 容器里找不到浏览器，是死代码；现改为调 camofox 渲染并
      取回 DOM / cookie / UA，browser_fetch 契约不变，插件主体零改动。
形态：服务端渲染的静态 HTML（非 Inertia / 非 JSON 接口）。
"""

from __future__ import annotations

import asyncio
import html as _html
import importlib
import json
import re
import sys
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


# ---- 宿主 SDK 握手 ----

# ---------- 与宿主握手：取到宿主校验时真正会比对的那些类对象 ----------
#
# 不能直接 ``from amane.plugin import ...``：宿主判定插件是否合法时用的是
# ``amane.plugins.api.FilmSourcePlugin`` 这个具体对象，而 ``amane.plugin`` 只是
# 再导出壳；打包版（PyInstaller）下两条路径可能解析到不同的类对象，
# ``issubclass()`` 为假，宿主报 "plugin.py must define a FilmSourcePlugin ...
# subclass named Plugin"——即便插件代码完全正确。
#
# 解法与 supjav / fc2ppvdb / javarchive 插件一致：按优先级走
# ``importlib.import_module``，优先命中宿主自己在用的模块。

_SDK_API_NAMES = (
    "FailureReason",
    "FetchOptions",
    "FilmSourcePlugin",
    "FilmSourceProvider",
    "MediaMetadata",
    "PluginContext",
    "RequestError",
    "SearchQuery",
    "SourceCapability",
    "SourceDescriptor",
    "SourceError",
    "WebClient",
)

# (模块, 该模块负责提供的名字) —— 顺序即优先级
_API_PLAN = (
    ("amane.plugins.api", ("FilmSourcePlugin", "FilmSourceProvider", "PluginContext")),
    ("amane.plugins.models", ("SourceCapability", "SourceDescriptor")),
    ("amane.net.errors", ("FailureReason", "SourceError", "RequestError")),
    ("amane.net.http", ("WebClient",)),
    ("amane.crawlers.models", ("MediaMetadata", "SearchQuery", "FetchOptions")),
    ("amane.plugin", _SDK_API_NAMES),  # 兜底：作者 SDK 壳
)


def _load_host_api() -> tuple[dict[str, object], list[str], list[str]]:
    """按优先级把插件 API 凑齐，返回 (名字 -> 对象, 诊断行, 缺失的名字)。"""
    found: dict[str, object] = {}
    notes: list[str] = []
    for module_name, provided in _API_PLAN:
        try:
            module = importlib.import_module(module_name)
        except BaseException as exc:  # 任何一种失败都只记一笔，继续尝试后面的模块
            notes.append(f"[x] {module_name}: {type(exc).__name__}: {exc}")
            continue
        notes.append(f"[v] {module_name}: {getattr(module, '__file__', '?')}")
        for name in provided:
            if name in found or not hasattr(module, name):
                continue
            found[name] = getattr(module, name)
    missing = [name for name in _SDK_API_NAMES if name not in found]
    return found, notes, missing


_API, _IMPORT_NOTES, _MISSING_API = _load_host_api()


def _write_import_report() -> None:
    """把导入实况写进插件目录，便于核对基类身份；任何异常都不允许影响加载。"""
    try:
        canonical: object | None = None
        try:
            canonical = importlib.import_module("amane.plugins.api").FilmSourcePlugin
        except BaseException:
            pass
        base = _API.get("FilmSourcePlugin")
        lines = [
            "# amane 插件导入实况（排查加载失败时先看这个文件）",
            f"插件文件 : {__file__}",
            f"Python   : {sys.version.split()[0]}",
            f"frozen   : {getattr(sys, 'frozen', None)}",
            f"执行文件 : {getattr(sys, 'executable', '?')}",
            f"amane    : {getattr(sys.modules.get('amane'), '__file__', '未导入')}",
            "",
            "## 候选模块导入结果",
            *_IMPORT_NOTES,
            "",
            "## 基类身份",
            f"本插件用的 FilmSourcePlugin   = {base!r}",
            f"宿主 manager 比对用的那个     = {canonical!r}",
            f"两者是同一对象                = {base is canonical}",
            "",
            "## 缺失的名字",
            "（无）" if not _MISSING_API else ", ".join(_MISSING_API),
        ]
        Path(__file__).with_name("import-report.txt").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
    except BaseException:
        pass


_write_import_report()

if _MISSING_API:  # pragma: no cover - 只有宿主 API 与插件不兼容时才会走到
    raise ImportError(
        "amane 插件 API 不完整，缺少: "
        + ", ".join(_MISSING_API)
        + "；诊断: "
        + " | ".join(_IMPORT_NOTES)
    )

FailureReason = _API["FailureReason"]
FetchOptions = _API["FetchOptions"]
FilmSourcePlugin = _API["FilmSourcePlugin"]
FilmSourceProvider = _API["FilmSourceProvider"]
MediaMetadata = _API["MediaMetadata"]
PluginContext = _API["PluginContext"]
RequestError = _API["RequestError"]
SearchQuery = _API["SearchQuery"]
SourceCapability = _API["SourceCapability"]
SourceDescriptor = _API["SourceDescriptor"]
SourceError = _API["SourceError"]
WebClient = _API["WebClient"]


# ---------- 站点常量 ----------

BASE = "https://fd2ppv.cc"
IMAGE_HOST = "https://contents.fc2.com"


# ---------- 纯函数：番号 / 日期 / 时长 / 图片 ----------

_FC2_RE = re.compile(r"^FC2(?:[-_\s]?PPV)?[-_\s]*(\d{4,9})$", re.I)
_DIGITS_RE = re.compile(r"^\s*(\d{4,9})\s*$")


def _fc2_digits(raw: str) -> str | None:
    """把 FC2 番号的各种写法归一成纯数字串；不是 FC2 就返回 None。"""
    s = (raw or "").strip()
    if not s:
        return None
    m = _FC2_RE.match(s) or _DIGITS_RE.match(s)
    return m.group(1) if m else None


def _norm_date(raw: str) -> str | None:
    s = _squash(raw)
    if not s:
        return None
    m = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.match(r"(\d{4})[-/.](\d{1,2})", s)
    if m:
        y, mo = (int(x) for x in m.groups())
        return f"{y:04d}-{mo:02d}"
    return s


def _norm_duration(raw: str) -> int | None:
    """``H:MM:SS`` / ``MM:SS`` / ``MM`` → 分钟；全零或解析不出返回 None。"""
    s = _squash(raw)
    if not s:
        return None
    parts = [p for p in re.split(r"[:\s]+", s) if p]
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        h, m = nums[0], nums[1]
    elif len(nums) == 2:
        h, m = 0, nums[0]
    elif len(nums) == 1:
        h, m = 0, nums[0]
    else:
        return None
    total = h * 60 + m
    return total or None


_THUMB_WRAP_RE = re.compile(r"^https?://contents-thumbnail2\.fc2\.com/w\d+/", re.I)


def _canonical_image_url(url: str) -> str:
    """还原被 FC2 缩略图域包裹的原始图地址，并补全协议相对 URL。"""
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    return _THUMB_WRAP_RE.sub("https://", u)


def _unique(items) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = (item or "").strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


# ---------- 纯函数：文本 ----------

_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def _strip_tags(fragment: str) -> str:
    return _TAG_STRIP_RE.sub(" ", fragment or "")


def _squash(text: str) -> str:
    return _SPACE_RE.sub(" ", (text or "")).strip()


def _text_of(fragment: str) -> str:
    """去标签 + 解 HTML 实体 + 折叠空白。"""
    return _squash(_html.unescape(_strip_tags(fragment)))


def _safe_name(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z._-]+", "_", (text or "").strip())[:80] or "x"


# ---------- 纯函数：详情页解析 ----------

_TITLE_H1_RE = re.compile(
    r'<h1[^>]*class="[^"]*work-title[^"]*"[^>]*>(.*?)</h1>', re.S | re.I
)
_META_DESC_RE = re.compile(
    r'<meta[^>]+name="description"[^>]+content="([^"]*)"', re.S | re.I
)
_TITLE_PREFIX_RE = re.compile(r"^\s*FC2\s*(?:PPV)?\s*[-_]?\s*\d+\s*", re.I)
_LD_JSON_RE = re.compile(
    r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I
)
_META_PAIR_RE = re.compile(
    r'<div[^>]*class="[^"]*work-meta-label[^"]*"[^>]*>(.*?)</div>\s*'
    r'<div[^>]*class="[^"]*work-meta-value[^"]*"[^>]*>(.*?)</div>',
    re.S | re.I,
)
_WORK_TAGS_RE = re.compile(
    r'<div[^>]*class="[^"]*work-tags[^"]*"[^>]*>(.*?)</div>', re.S | re.I
)
_TAG_LINK_RE = re.compile(r'<a[^>]+href="[^"]*/tags/[^"]*"[^>]*>(.*?)</a>', re.S | re.I)
_WORK_PHOTOS_RE = re.compile(
    r'<div[^>]*class="[^"]*work-photos[^"]*"[^>]*>(.*?)</div>', re.S | re.I
)
_ARTIST_RE = re.compile(
    r'<h3[^>]*class="[^"]*artist-name[^"]*"[^>]*>(.*?)</h3>', re.S | re.I
)

_UNKNOWN_LABELS = {"", "不詳", "不详"}

_CHALLENGE_TITLE_RE = re.compile(
    r"<title>\s*(just a moment|attention required|请稍候|un momento|momentito|お待ちください|しばらくお待ち|verificación de seguridad)",
    re.I,
)
# ⚠ 不要加 "challenge-platform"：CF 通过挑战后的正常页面也含该遥测脚本引用
# （实测 fd2ppv 正常详情页 88KB 里有），会误判。窄标记只在挑战页出现。
_CHALLENGE_MARKERS = (
    "cf_chl_opt",
    "cf-browser-verification",
    "enable javascript and cookies to continue",
    "cf-turnstile",
)


def _is_challenge(html: str) -> bool:
    """判断响应正文是不是 Cloudflare 挑战 / 拦截页。"""
    head = (html or "")[:8000]
    if _CHALLENGE_TITLE_RE.search(head):
        return True
    low = head.lower()
    return any(marker in low for marker in _CHALLENGE_MARKERS)


def _extract_work_fields(html: str) -> dict:
    """从详情页 HTML 里抽出全部目标字段（纯函数，无副作用）。"""
    text = html or ""

    # 1) .work-meta 的「标签 → 值」表
    meta: dict[str, str] = {}
    for m in _META_PAIR_RE.finditer(text):
        label = _text_of(m.group(1))
        if label and label not in meta:
            meta[label] = _text_of(m.group(2))

    # 2) 番号（h1.work-title）
    hm = _TITLE_H1_RE.search(text)
    number = _text_of(hm.group(1)) if hm else ""

    # 3) 标题：JSON-LD description 优先（已去前缀），meta description 兜底
    title = ""
    lm = _LD_JSON_RE.search(text)
    if lm:
        try:
            ld = json.loads(lm.group(1))
        except Exception:  # noqa: BLE001 - LD 坏了不影响其它字段
            ld = None
        if isinstance(ld, dict):
            title = _squash(str(ld.get("description") or ""))
    if not title:
        dm = _META_DESC_RE.search(text)
        if dm:
            title = _TITLE_PREFIX_RE.sub("", _text_of(dm.group(1))).strip()

    # 4) 图片：FC2 官方域 = 封面；其余（xximgs）= 剧照墙
    poster = ""
    gallery: list[str] = []
    pm = _WORK_PHOTOS_RE.search(text)
    if pm:
        for raw in _squash(_strip_tags(pm.group(1))).split():
            url = _canonical_image_url(raw)
            if not url.startswith("http"):
                continue
            if "contents.fc2.com" in url:
                poster = url
            else:
                gallery.append(url)

    # 5) 标签（必须限定在 .work-tags 内，否则会命中导航链接「タグ」）
    tags: list[str] = []
    tm = _WORK_TAGS_RE.search(text)
    if tm:
        tags = [_text_of(x) for x in _TAG_LINK_RE.findall(tm.group(1))]

    # 6) 女优（过滤「不詳」）
    actors = [_text_of(x) for x in _ARTIST_RE.findall(text)]

    def _clean(value: str | None) -> str | None:
        v = _squash(value or "")
        return None if v in _UNKNOWN_LABELS else v

    return {
        "number": number,
        "title": title,
        "release": _norm_date(meta.get("配信日", "")),
        "runtime": _norm_duration(meta.get("収録時間", "")),
        "studio": _clean(meta.get("販売者")),
        "category": _clean(meta.get("カテゴリ")),
        "tags": _unique([t for t in tags if t != "タグ"]),
        "actors": _unique([a for a in actors if _clean(a)]),
        "poster": poster,
        "gallery": _unique(gallery),
    }


class Fd2PpvConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(
        default=BASE,
        title="站点地址",
        description="fd2ppv.cc 的基址；换镜像站时改这里。",
    )
    detail_template: str = Field(
        default="{base}/articles/{digits}",
        title="详情页模板",
        description="由番号拼详情页 URL 的模板，占位符 {base} 与 {digits}。",
    )

    include_cover: bool = Field(
        default=True, title="抓取封面",
        description="把 FC2 官方封面写进 poster_urls / thumb_urls。",
    )
    include_gallery: bool = Field(
        default=True, title="抓取剧照",
        description="把详情页剧照墙（xximgs 图）写进 extrafanart。",
    )
    include_tags: bool = Field(
        default=True, title="抓取标签",
        description="把作品标签（中出し / コスプレ …）写进 tags。",
    )
    include_actresses: bool = Field(
        default=True, title="抓取女优",
        description="把 .artist-name 写进 actors；「不詳」会被自动过滤。",
    )
    max_tags: int = Field(
        default=0, title="标签上限",
        description="最多写入多少个标签；0 表示不限制。",
    )
    drop_category_tag: bool = Field(
        default=True, title="去掉分类同名标签",
        description="标签里若出现与「カテゴリ」同名的项（如 未流出），写入前去掉。",
    )

    user_agent: str = Field(
        default="", title="User-Agent",
        description="留空用内置的桌面 Chrome UA；过 CF 时必须与 cf_clearance 配套。",
    )
    cookie: str = Field(
        default="", title="手工 Cookie",
        description="手工填 cf_clearance=...；一般留空，让插件自己过挑战。",
    )
    session_ttl: int = Field(
        default=3600, title="会话有效期(秒)",
        description="cf_clearance 会话缓存多久后重新获取。",
    )

    browser_fallback: bool = Field(
        default=True, title="camofox 过挑战",
        description="撞 Cloudflare 时调反检测浏览器渲染详情页并直接取回 HTML。",
    )
    browser_headless: bool = Field(
        default=False, title="无头模式（已废弃）",
        description="camofox 版忽略此选项；渲染方式由 camofox 服务端决定。",
    )
    render_backend: str = Field(
        default="solver", title="渲染后端",
        description="solver=FlareSolverr 兼容服务优先、camofox 自动兜底；camofox=只用 camofox 渲染。",
    )
    solver_url: str = Field(
        default="http://127.0.0.1:8191", title="solver 服务地址",
        description="FlareSolverr 兼容服务的 /v1 地址；与 amane 同机时保持默认。",
    )
    solver_session: str = Field(
        default="", title="solver 会话名",
        description="FlareSolverr 持久会话 ID（浏览器实例保活、cookie 复用）。⚠ 实测 TRAWL v1.12 的 session 会 Scrape deadline exceeded，保持留空走无会话模式（每次新起实例，稳定）。",
    )
    browser_path: str = Field(
        default="", title="浏览器路径（已废弃）",
        description="camofox 版不再查找本机浏览器；保留字段只为兼容旧配置。",
    )
    browser_profile: str = Field(
        default="", title="浏览器 profile 目录（已废弃）",
        description="会话持久化由 camofox 服务端按 camofox 会话 ID 管理；保留字段只为兼容旧配置。",
    )
    browser_proxy: str = Field(
        default="", title="浏览器代理（已废弃）",
        description="camofox 的出站代理由容器环境（/opt/camofox/camofox.env）统一配置。",
    )
    camofox_url: str = Field(
        default="http://127.0.0.1:9377", title="camofox 服务地址",
        description="camofox-browser 服务的 HTTP 地址；与 amane 同机时保持默认。",
    )
    camofox_user_id: str = Field(
        default="", title="camofox 会话 ID",
        description="浏览器会话隔离 ID，cookie 与持久化 profile 按它隔离；留空用插件 ID（solver.fd2ppv）。",
    )
    camofox_api_key: str = Field(
        default="",
        title="camofox API 密钥",
        description=(
            "填容器的 CAMOFOX_API_KEY 后可导出 cf_clearance 供后续 HTTP 直连复用"
            "（省浏览器调用）；留空则每次撞挑战都走 camofox 渲染（仍能出数据，只是慢）。"
        ),
    )
    challenge_timeout: int = Field(
        default=45, title="过挑战超时(秒)",
        description="等待 Cloudflare 挑战通过的最长时间。",
    )

    request_retries: int = Field(
        default=2, title="重试次数",
        description="普通请求失败后的重试次数。",
    )
    request_retry_delay: float = Field(
        default=1.5, title="重试间隔(秒)",
        description="重试的起始间隔，逐次递增。",
    )

    report_misses: bool = Field(
        default=False, title="未命中报错",
        description="开启后未命中会抛 SourceError 让 Amane 记录，而不是静默返回 None。",
    )
    debug_dump: bool = Field(
        default=False, title="调试日志",
        description="把流程写入插件数据目录下的 debug/debug.log。",
    )
    debug_save_pages: bool = Field(
        default=False, title="保存页面",
        description="把抓到的 HTML 存进 debug/ 便于排查。",
    )


def _metadata_field_names() -> set[str]:
    """宿主 MediaMetadata 认得的字段名；拿不到就返回空集（不过滤）。"""
    try:
        fields = getattr(MediaMetadata, "model_fields", None)  # pydantic v2
        if callable(fields) or fields is None:
            fields = getattr(MediaMetadata, "__fields__", {})  # pydantic v1
        return set(fields.keys())
    except Exception:  # noqa: BLE001
        return set()


class Fd2PpvProvider(FilmSourceProvider):
    """番号 → /articles/<digits> 详情页。"""

    def __init__(self, context: PluginContext, config: Fd2PpvConfig) -> None:
        self._http = context.http_client
        self._web: WebClient = context.web_client
        self._config = config
        self._data_dir = Path(context.data_dir)
        self._debug_dir = self._data_dir / "debug"
        self._session: dict | None = None
        self._session_lock: asyncio.Lock | None = None

    # ---------- 主流程 ----------

    async def fetch(self, query, options=None):
        number = (query.number or "").strip()
        if not number:
            self._log("跳过：查询里没有番号")
            return None
        digits = _fc2_digits(number)
        if not digits:
            self._log(f"跳过：{number} 不是 FC2 番号（本站只收录 FC2-PPV-<数字>）")
            return None
        url = self._detail_url(digits)
        self._log(f"=== 开始 {number} digits={digits} → {url}")

        text, err = await self._get(url)
        if err:
            return self._miss(number, [err])
        if not text:
            return self._miss(number, ["空响应"])
        if _is_challenge(text):
            return self._miss(number, ["撞到 Cloudflare 挑战页，浏览器兜底也没过"])
        if self._config.debug_save_pages:
            self._dump(f"{_safe_name(digits)}.html", text)

        data = _extract_work_fields(text)
        page_number = _fc2_digits(data.get("number") or "")
        if page_number and page_number.lstrip("0") != digits.lstrip("0"):
            self._log(f"番号不符：页面 {page_number} ≠ 目标 {digits}")
            return self._miss(number, [f"详情页番号不符：{page_number}"])
        if not data.get("title"):
            return self._miss(number, ["详情页没有标题（站点可能改版 / 未收录）"])
        return self._build_meta(number, digits, url, data)

    def _build_meta(self, number: str, digits: str, url: str, data: dict):
        kwargs: dict[str, object] = {
            "number": number,
            "title": data["title"],
            "source_url": url,
            "external_id": digits,
        }
        if data.get("release"):
            kwargs["release"] = data["release"]
        if data.get("runtime"):
            kwargs["runtime"] = data["runtime"]
        if data.get("studio"):
            kwargs["studio"] = data["studio"]

        tags = list(data.get("tags") or [])
        if self._config.drop_category_tag and data.get("category"):
            tags = [t for t in tags if t != data["category"]]
        if self._config.max_tags > 0:
            tags = tags[: self._config.max_tags]
        if self._config.include_tags and tags:
            kwargs["tags"] = tags

        if self._config.include_actresses and data.get("actors"):
            kwargs["actors"] = list(data["actors"])
        if self._config.include_cover and data.get("poster"):
            kwargs["poster_urls"] = [data["poster"]]
            kwargs["thumb_urls"] = [data["poster"]]
        if self._config.include_gallery and data.get("gallery"):
            kwargs["extrafanart"] = list(data["gallery"])

        allowed = _metadata_field_names()
        if allowed:
            kwargs = {k: v for k, v in kwargs.items() if k in allowed}

        self._log(
            "组装完成: " + ", ".join(f"{k}={str(v)[:60]}" for k, v in kwargs.items())
        )
        return MediaMetadata(**kwargs)  # type: ignore[misc]

    def _detail_url(self, digits: str) -> str:
        base = (self._config.base_url or BASE).rstrip("/")
        template = self._config.detail_template or "{base}/articles/{digits}"
        return template.replace("{base}", base).replace("{digits}", digits)

    def _miss(self, number: str, notes: list[str]):
        detail = "; ".join(notes) if notes else "没有任何可用来源"
        self._log(f"未命中 {number}：{detail}")
        if self._config.report_misses:
            raise SourceError(  # type: ignore[misc]
                FailureReason.NO_USABLE_METADATA, detail=f"solver.fd2ppv: {detail}"
            )
        return None

    # ---------- 网络 ----------

    async def _get(self, url: str) -> tuple[str | None, str | None]:
        """带退避重试的 GET。404 直接判未收录；撞挑战则起浏览器兜底。"""
        attempts = max(0, self._config.request_retries) + 1
        refresh_left = 1 if self._config.browser_fallback else 0
        delay = self._config.request_retry_delay
        last_err = "未知错误"
        index = 0
        while index < attempts:
            index += 1
            challenged = False
            try:
                text = await self._http.get_html(
                    url, headers=self._headers(), cookies=self._cookie_dict()
                )
                if text and not _is_challenge(text):
                    return text, None
                if text:
                    challenged = True
                    last_err = "Cloudflare 挑战页（HTTP 200，但正文是挑战页）"
                else:
                    last_err = "空响应"
            except SourceError as exc:  # type: ignore[misc]
                status = getattr(exc, "http_status", None)
                reason = getattr(getattr(exc, "reason", None), "value", str(exc))
                if status in (404, 410):
                    return None, f"HTTP {status}：站点未收录 {url}"
                if reason in ("cloudflare_challenge", "cloudflare_blocked") or status == 403:
                    challenged = True
                last_err = f"HTTP {status or '-'} {reason}"
            except Exception as exc:  # noqa: BLE001 - 任何异常都要落到诊断里
                last_err = f"{type(exc).__name__}: {exc}"

            if challenged and refresh_left > 0:
                refresh_left -= 1
                self._session = None  # 旧的 clearance 可能过期了，清掉重拿
                page = await self._browser_fetch_page(url)
                if page:
                    self._log(f"浏览器兜底取回详情页：{url}")
                    return page, None
                last_err = f"{last_err}（Cloudflare 拦截，浏览器兜底也没拿到）"

            if index < attempts:
                self._log(f"抓取失败（{last_err}），{delay:.1f}s 后重试（{index}/{attempts - 1}）")
                await asyncio.sleep(delay)
                delay += self._config.request_retry_delay
        return None, last_err

    # ---------- Cloudflare 会话（cf_clearance + 配套 UA）----------
    #
    # 详情页整片在 Cloudflare 托管挑战后面，且 cf_clearance 是 HttpOnly 的
    # （document.cookie 读不到），只能靠 CDP 的 Network.getCookies 导出。
    # 这里起一次有头 Chrome（立刻最小化）直接导航到**详情页本身**：
    # 既让挑战在真正需要的路径上过掉，又顺手把 DOM 取回来——省掉一次请求。
    # 拿到的 cookie 同时落盘，供后续纯 HTTP 请求复用。

    def _session_path(self) -> Path:
        return self._data_dir / "cf_session.json"

    def _browser_profile_dir(self) -> Path:
        configured = (self._config.browser_profile or "").strip()
        return Path(configured) if configured else (self._data_dir / "browser-profile")

    def _read_session_file(self) -> dict | None:
        try:
            raw = json.loads(self._session_path().read_text(encoding="utf-8") or "{}")
        except Exception:  # noqa: BLE001 - 没有这个文件属正常
            return None
        if not isinstance(raw, dict) or not raw.get("cookie_header"):
            return None
        age = time.time() - float(raw.get("ts") or 0)
        if age > max(60, self._config.session_ttl):
            return None
        raw["age"] = int(age)
        return raw

    def _load_session(self) -> dict | None:
        """取当前可用的 Cloudflare 会话：手填 cookie → 内存 → 磁盘。"""
        if self._config.cookie.strip():
            return {
                "cookie_header": self._config.cookie.strip(),
                "user_agent": self._config.user_agent.strip() or _DEFAULT_UA,
                "source": "config",
            }
        if self._session:
            return self._session
        from_disk = self._read_session_file()
        if from_disk:
            from_disk["source"] = "disk"
            self._session = from_disk
        return self._session

    def _save_session(self, session: dict) -> None:
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            self._session_path().write_text(
                json.dumps(session, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001
            pass

    def _headers(self) -> dict[str, str]:
        session = self._load_session() or {}
        ua = session.get("user_agent") or self._config.user_agent.strip() or _DEFAULT_UA
        return {**_BROWSER_HEADERS, "User-Agent": ua}

    def _cookie_dict(self) -> dict[str, str] | None:
        session = self._load_session()
        if not session:
            return None
        jar: dict[str, str] = {}
        for item in (session.get("cookie_header") or "").split(";"):
            name, _, value = item.strip().partition("=")
            if name and value:
                jar[name] = value
        return jar or None

    async def _browser_fetch_page(self, url: str) -> str | None:
        """调 camofox 渲染详情页，过掉挑战后把 DOM HTML 返回；顺手缓存 cookie。"""
        if not self._config.browser_fallback:
            return None
        if self._session_lock is None:
            self._session_lock = asyncio.Lock()
        async with self._session_lock:
            self._log(f"Cloudflare 挑战：调 camofox 渲染（{url}）")
            try:
                result = await asyncio.to_thread(
                    browser_fetch,
                    url,
                    profile_dir=self._browser_profile_dir(),
                    browser_path=(self._config.browser_path or "").strip() or None,
                    headless=self._config.browser_headless,
                    proxy=(self._config.browser_proxy or "").strip() or None,
                    challenge_timeout=self._config.challenge_timeout,
                    camofox_url=(self._config.camofox_url or "").strip(),
                    camofox_user_id=(self._config.camofox_user_id or "").strip(),
                    camofox_api_key=(self._config.camofox_api_key or "").strip(),
                    render_backend=(self._config.render_backend or "solver").strip(),
                    solver_url=(self._config.solver_url or "").strip(),
                    solver_session=(self._config.solver_session or "").strip(),
                    log_path=self._debug_dir / "camofox.log",
                )
            except Exception as exc:  # noqa: BLE001 - camofox 不可达也要给出原因
                self._log(f"camofox 渲染失败：{type(exc).__name__}: {exc}")
                if self._config.debug_save_pages:
                    self._dump("cloudflare.error.txt", f"{type(exc).__name__}: {exc}\n")
                return None

            for line in result.get("diag") or []:
                self._log(f"  camofox 诊断 {line}")

            # cookie 尽力缓存：配了 API key 且导出成功时，后续 HTTP 直连可复用，
            # 省掉浏览器调用；导不出也不影响本次结果（HTML 已经在手里）。
            names = [c.get("name") for c in result.get("cookies") or []]
            if names:
                session = {
                    "cookie_header": result.get("cookie_header") or "",
                    "user_agent": result.get("user_agent") or _DEFAULT_UA,
                    "ts": time.time(),
                    "source": "camofox",
                }
                self._session = session
                self._save_session(session)
                self._log(
                    f"过挑战成功：cookies={names} "
                    f"cf_clearance={'有' if 'cf_clearance' in names else '无'}"
                )
            elif result.get("html") and not result.get("blocked"):
                self._log("camofox 渲染成功但未导出 cookie（未配 API key？）：本次 HTML 仍有效。")
            else:
                self._log("camofox 始终停在挑战页。可看 debug/cloudflare.last.html。")

            html = result.get("html") or ""
            if html and not _is_challenge(html):
                return html
            if self._config.debug_save_pages and result.get("raw_html"):
                self._dump("cloudflare.last.html", result["raw_html"])
            return None

    # ---------- 诊断 ----------

    def _log(self, message: str) -> None:
        if not self._config.debug_dump:
            return
        try:
            self._debug_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with (self._debug_dir / "debug.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] {message}\n")
        except Exception:  # noqa: BLE001 - 日志失败不能影响抓取
            pass

    def _dump(self, name: str, text: str) -> None:
        try:
            self._debug_dir.mkdir(parents=True, exist_ok=True)
            (self._debug_dir / name).write_text(text, encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


class Plugin(FilmSourcePlugin):
    """放在 ``{数据目录}/plugins/sources/solver.fd2ppv/`` 下的 plugin.py 必须导出此类。"""

    config_model = Fd2PpvConfig

    @classmethod
    def descriptor(cls):
        return SourceDescriptor(
            id="solver.fd2ppv",
            name="fd2ppv.cc (FC2 元数据, camofox)",
            version="0.3.1",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"fc2"}),
            metadata_fields=frozenset(
                {
                    "title",
                    "release",
                    "runtime",
                    "studio",
                    "tags",
                    "actors",
                    "poster_urls",
                    "thumb_urls",
                    "extrafanart",
                    "source_url",
                    "external_id",
                }
            ),
            urls=(BASE, IMAGE_HOST),
            rate_limit=1.0,
        )

    def build(self, context, config):
        if not isinstance(config, Fd2PpvConfig):
            raise TypeError("unexpected config type")
        return Fd2PpvProvider(context, config)


# ============================================================================
#  camofox-browser 客户端（替代原「本机 Chrome + 手写 CDP」浏览器模块）
#
#  本站详情页整片在 Cloudflare Managed Challenge 后面，curl_cffi 过不去。
#  原实现在本机拉起 Chrome 过挑战，但 amane 常年跑在 Armbian 容器里，
#  find_browser() 永远落空——浏览器兜底是死代码。现改为调用同机的
#  camofox-browser 服务（Camoufox 反检测 Firefox + Playwright，host 网络，
#  HTTP :9377，出站走 sing-box 代理），由它开标签渲染页面并返回
#  DOM / cookie / UA。
#
#  browser_fetch 的签名与返回 dict 与原 CDP 版完全一致，插件主体零改动；
#  仅新增 camofox_url / camofox_user_id / camofox_api_key 三个参数，
#  由 _browser_fetch_page 从配置透传。
#
#  只用标准库（urllib），因为插件跑在打包好的 amane 里，装不了第三方包。
#  本机/内网服务必须显式绕过代理：urllib 默认读 http_proxy 环境变量，
#  127.0.0.1:9377 也会被发去代理，表现为「camofox 不可达」。
# ============================================================================

from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

_CAMOFOX_DEFAULT_URL = "http://127.0.0.1:9377"
_CAMOFOX_DEFAULT_USER = "solver.fd2ppv"

# 挑战判定 v3（v0.2.3）：以 title 多语言词为主判定，全文只留「窄标记」。
# ⚠ 不能用 "challenge-platform" 当全文标记：CF 通过挑战后会在正常页面里
# 继续注入 /cdn-cgi/challenge-platform/ 的遥测脚本引用（实测 fd2ppv 正常
# 详情页 88KB 里就有），宽标记会把真实页面误判成挑战页、丢掉已拿到的数据。
# 渲染结果的挑战判定（模块自有命名，避免覆盖主体的 _CHALLENGE_TITLE_RE）
_RENDER_TITLE_RE = re.compile(r"<title>([^<]{0,120})</title>", re.I | re.S)
_RENDER_TITLE_WORDS = re.compile(
    r"just a moment|un momento|momentito|请稍候|お待ちください|しばらくお待ち|"
    r"checking your browser|attention required|verificación de seguridad|安全验证",
    re.I,
)
CHALLENGE_MARKERS = (
    # 结构窄标记：实测仅在挑战页出现（正常页不含 cf_chl_opt / cf-chl / cf-turnstile）
    "cf_chl_opt",
    "cf-chl",
    "cf-turnstile",
    "cf-browser-verification",
    # 验证进行中文案（同样只在挑战页）
    "performing security verification",
    "verificación de seguridad en curso",
    "enable javascript and cookies to continue",
)


def looks_blocked(html: str) -> bool:
    text = html or ""
    m = _RENDER_TITLE_RE.search(text[:8000])
    if m and _RENDER_TITLE_WORDS.search(m.group(1)):
        return True
    low = text[:20000].lower()
    return any(marker in low for marker in CHALLENGE_MARKERS)


class CamofoxError(RuntimeError):
    pass


# ---- 渲染后端：solver（FlareSolverr 兼容服务）----
#
# amane 自带的浏览器后端体系里 solver 是一等公民（BrowserBackendName.SOLVER），
# 实测它对 fd2ppv 的挑战一次通过（底层同为 Camoufox 内核）。与 camofox 的分工：
#   * solver：request.get 一次拿到渲染完成的 HTML，快且稳；不支持外部注入
#     cookie（FlareSolverr API 没有 cookies/headers 参数）——fd2ppv 无登录
#     需求，不受影响；cf_clearance 由它自己过盾拿到并保存在会话实例里。
#   * camofox：会话按 userId 持久化、persistence 养会话，作为兜底。
# 实测注意：solver 拿到的 cf_clearance 与普通 HTTP 不通用（新 CF 绑 TLS 指纹），
# 所以 solver 只做全渲染，不做「拿 cookie 供直连复用」。


def solver_request_get(
    solver_url: str,
    url: str,
    session: str = "",
    max_timeout_s: float = 60.0,
    diag: list[str] | None = None,
) -> dict | None:
    """FlareSolverr 兼容 ``request.get``：渲染 ``url`` 并过 CF。

    返回 ``{"html", "cookies", "cookie_header", "user_agent"}``；任何失败
    （服务不可达 / 非 ok 应答 / 应答缺 solution）返回 ``None``，由调用方
    决定是否落到 camofox 兜底。``session`` 非空时使用 FlareSolverr 持久
    会话（浏览器实例保活，clearance 留在实例里，重复访问快一个量级）。
    """
    diag = diag if diag is not None else []
    base = (solver_url or "").strip().rstrip("/")
    if not base:
        return None
    payload: dict = {
        "cmd": "request.get",
        "url": url,
        "maxTimeout": int(max(5000, float(max_timeout_s) * 1000)),
    }
    if (session or "").strip():
        payload["session"] = session.strip()
    opener = build_opener(ProxyHandler({}))  # 内网服务，绕过环境代理
    request = Request(
        base + "/v1",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=max(30.0, float(max_timeout_s) + 30.0)) as response:
            data = json.loads(response.read().decode("utf-8", "replace") or "{}")
    except Exception as exc:  # noqa: BLE001
        diag.append(f"solver 请求失败: {type(exc).__name__}: {exc}")
        return None
    if data.get("status") != "ok":
        diag.append(f"solver 应答非 ok: {data.get('status')} {str(data.get('message'))[:80]}")
        return None
    solution = data.get("solution")
    if not isinstance(solution, dict):
        diag.append("solver 应答缺 solution")
        return None
    items = solution.get("cookies")
    cookies = [c for c in (items or []) if isinstance(c, dict) and c.get("name")]
    header = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    return {
        "html": solution.get("response") or "",
        "cookies": cookies,
        "cookie_header": header,
        "user_agent": solution.get("userAgent"),
    }


class CamofoxClient:
    """camofox-browser REST API 的同步薄封装（在 to_thread 线程里调用）。"""

    def __init__(self, base_url: str, user_id: str, timeout: float = 90.0) -> None:
        self._base = (base_url or _CAMOFOX_DEFAULT_URL).rstrip("/")
        self._user = user_id or _CAMOFOX_DEFAULT_USER
        self._timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        headers: dict | None = None,
        timeout: float | None = None,
    ) -> dict:
        opener = build_opener(ProxyHandler({}))  # 内网服务，绕过环境代理
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(self._base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        with opener.open(request, timeout=timeout or self._timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace") or "{}")

    def open_tab_blank(self) -> tuple[str, dict]:
        """开一个空白标签（about:blank，秒回）。

        不直接 ``POST /tabs`` 带目标 URL：camofox 服务端的建标签是同步
        ``goto(waitUntil=commit)``，Cloudflare 对深链接「罚站」（连响应头
        都不回）时建标签直接 500 销毁。空白页不受影响，导航交给
        :meth:`navigate_via_js` 由页面自身发起。
        """
        data = self._request("POST", "/tabs", {"userId": self._user, "sessionKey": self._user})
        tab_id = data.get("tabId")
        if not tab_id:
            raise CamofoxError(f"camofox 建标签失败: {data}")
        return str(tab_id), data

    def navigate_via_js(self, tab_id: str, url: str) -> None:
        """用 ``location.assign`` 触发导航，立即返回不等加载。

        与原 CDP 版 ``Page.navigate`` + 轮询相同的思路：挑战页/罚站路径
        由轮询循环负责等待，不把命运押在同步 goto 上。URL 经 json 转义。
        """
        expression = f"location.assign({json.dumps(url)}); 'nav-ok'"
        self.evaluate(tab_id, expression, timeout=20)

    def evaluate(self, tab_id: str, expression: str, timeout: float = 30.0):
        data = self._request(
            "POST",
            f"/tabs/{quote(tab_id)}/evaluate",
            {"userId": self._user, "expression": expression},
            timeout=timeout,
        )
        if data.get("error"):
            raise CamofoxError(f"evaluate 失败: {data['error']}")
        return data.get("result")

    def close_tab(self, tab_id: str) -> None:
        try:
            self._request(
                "DELETE", f"/tabs/{quote(tab_id)}?userId={quote(self._user)}", timeout=15
            )
        except Exception:  # noqa: BLE001 - 关标签失败由 camofox 空闲回收兜底
            pass

    def export_cookies(self, api_key: str) -> list[dict]:
        """导出会话 cookie（storage_state 是敏感端点，需 Bearer CAMOFOX_API_KEY）。

        返回 Playwright 格式的 cookie 数组（name/value/domain/...），字段与
        原 CDP Network.getCookies 足够接近：消费方只用 name/value 拼头。失败
        返回空列表——cookie 只是省浏览器调用的优化，不该拖垮渲染结果。
        """
        key = (api_key or "").strip()
        if not key:
            return []
        try:
            data = self._request(
                "GET",
                f"/sessions/{quote(self._user)}/storage_state",
                headers={"Authorization": f"Bearer {key}"},
                timeout=30,
            )
        except Exception:  # noqa: BLE001
            return []
        items = data.get("cookies")
        if not isinstance(items, list):
            return []
        return [c for c in items if isinstance(c, dict) and c.get("name")]


def browser_fetch(
    url: str,
    *,
    profile_dir: str | Path,  # 兼容保留：会话由 camofox 服务端按 userId 持久化
    browser_path: str | None = None,  # 兼容保留：忽略
    headless: bool = True,  # 兼容保留：忽略
    proxy: str | None = None,  # 兼容保留：出口由 camofox 容器 env 统一配置
    challenge_timeout: float = 45.0,
    stealth: bool = True,  # 兼容保留：Camoufox 内核自带反检测
    minimize: bool = False,  # 兼容保留：忽略
    log_path: str | Path | None = None,  # 兼容保留：忽略
    camofox_url: str = "",
    camofox_user_id: str = "",
    camofox_api_key: str = "",
    render_backend: str = "solver",
    solver_url: str = "",
    solver_session: str = "",
) -> dict:
    """渲染 ``url`` 并过 Cloudflare，取 DOM / cookie / UA。

    ``render_backend``：
      * ``"solver"``（默认）——先经 FlareSolverr 兼容服务（``solver_url``）
        全渲染，一次拿到成品页面；失败/被拦自动落到 camofox 兜底。
      * ``"camofox"``——只用 camofox（撞挑战等 ``challenge_timeout`` 秒）。

    返回 ``{"html", "cookies", "cookie_header", "user_agent", "url", "blocked"}``；
    页面一直停在挑战页则 ``html`` 为 ``None``、``blocked=True``，
    并在 ``raw_html`` 里给出当时的页面，便于事后判断到底卡在哪。
    """
    diag: list[str] = []

    # ---------- 渲染后端 1：solver（优先；FlareSolverr 兼容 /v1） ----------
    backend = (render_backend or "solver").strip().lower()
    if backend == "solver":
        if not (solver_url or "").strip():
            diag.append("render_backend=solver 但未配置 solver_url → 直接走 camofox")
        else:
            diag.append(f"渲染后端 solver: {solver_url.strip()} session={solver_session or '-'}")
            result = solver_request_get(
                solver_url, url, solver_session, float(challenge_timeout) + 15.0, diag)
            html = (result or {}).get("html") or ""
            if html and not looks_blocked(html):
                cookies = (result or {}).get("cookies") or []
                diag.append(f"solver 成功: html_len={len(html)} cookies={len(cookies)}")
                return {
                    "html": html,
                    "blocked": False,
                    "cookies": cookies,
                    "cookie_header": (result or {}).get("cookie_header") or "",
                    "user_agent": (result or {}).get("user_agent"),
                    "url": url,
                    "raw_html": html,
                    "diag": diag,
                }
            # solver 失败/被拦 → 落到下面的 camofox 段兜底
            diag.append("solver 未拿到有效页面 → 落到 camofox 兜底")
    else:
        diag.append(f"渲染后端 camofox（render_backend={backend}）")

    # ---------- 渲染后端 2：camofox（camofox 模式的主路径 / solver 模式的兜底） ----------
    client = CamofoxClient(
        camofox_url, camofox_user_id, timeout=max(30.0, float(challenge_timeout) + 30.0)
    )
    diag.append(f"camofox={client._base} user={client._user} timeout={challenge_timeout}s")

    tab_id: str | None = None
    html = ""
    ua = None
    final_url = None
    cookies: list[dict] = []
    try:
        tab_id, _opened = client.open_tab_blank()
        diag.append(f"tabId={tab_id} (about:blank)")

        # 由页面自身发起导航：CF 对直接 goto 深链接可能罚站（响应头都不回），
        # evaluate 的 location.assign 立即返回，等放行交给下面的轮询。
        client.navigate_via_js(tab_id, url)
        diag.append(f"navigate via location.assign → {url}")

        start = time.time()
        deadline = start + challenge_timeout
        # 轮询等挑战放行；与原 CDP 版一致：过了一半时间还卡着，就重新导航
        # 一次（有的挑战第一次只下发 tk 不自动跳转）。
        # location.assign 是异步的：轮询必须等 location.href 离开 about:blank
        # 才开始认 HTML，否则会把空白页当成「加载完成」提前收工。
        retried = False
        while time.time() < deadline:
            time.sleep(1.2)
            try:
                state = client.evaluate(
                    tab_id,
                    "JSON.stringify({href: location.href,"
                    " html: document.documentElement.outerHTML})",
                )
            except Exception:  # noqa: BLE001 - 导航中执行上下文会短暂失效
                continue
            if not state:
                continue
            try:
                page = json.loads(state) if isinstance(state, str) else (state or {})
            except ValueError:
                continue
            href = str(page.get("href") or "")
            candidate = str(page.get("html") or "")
            if href == "about:blank" or not candidate:
                continue  # 导航还没发生，继续等
            html = candidate
            if not looks_blocked(html):
                break
            if not retried and (time.time() - start) >= challenge_timeout * 0.55:
                retried = True
                diag.append("挑战卡住 → 重新导航一次")
                try:
                    client.navigate_via_js(tab_id, url)
                except Exception as exc:  # noqa: BLE001
                    diag.append(f"navigate failed: {type(exc).__name__}: {exc}")

        # 过关（或超时）后统一取 UA / 最终 URL / cookie
        try:
            ua = client.evaluate(tab_id, "navigator.userAgent")
        except Exception:  # noqa: BLE001
            pass
        try:
            final_url = client.evaluate(tab_id, "location.href")
        except Exception:  # noqa: BLE001
            pass
        cookies = client.export_cookies(camofox_api_key)
        if cookies:
            diag.append(f"cookies 导出 {len(cookies)} 条")
        else:
            diag.append("cookies 未导出（未配 camofox_api_key 或导出失败）")

        if looks_blocked(html or ""):
            # 失败时把现场信息留下来，省得反复猜
            for probe_expr, label in (
                ("document.title", "title"),
                ("document.readyState", "readyState"),
                ("String(navigator.webdriver)", "webdriver"),
                ("String(document.visibilityState)", "visibility"),
            ):
                try:
                    diag.append(f"{label}={client.evaluate(tab_id, probe_expr)}")
                except Exception:  # noqa: BLE001
                    pass
            diag.append(f"html_len={len(html or '')}")
    finally:
        if tab_id:
            client.close_tab(tab_id)

    blocked = (not html) or looks_blocked(html)
    header = "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name"))
    return {
        "html": None if blocked else html,
        "blocked": blocked,
        "cookies": cookies,
        "cookie_header": header,
        "user_agent": ua,
        "url": final_url or url,
        "raw_html": html,
        "diag": diag,
    }
