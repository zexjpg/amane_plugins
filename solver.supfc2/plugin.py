"""supfc2.com（FC2 素人片库）影片元数据插件（amane）。

站点结构（2026-09-29 用本机浏览器过 Cloudflare 后**实测**，非推断）
------------------------------------------------------------------

**① 整站在 Cloudflare Managed Challenge 后面。**
curl_cffi 任何指纹都只能拿到 ``cType: 'managed'`` 的挑战页（403），
无头 Chrome 也过不去；**只有有头 Chrome 能自动过关**。所以插件内置了一份
只用标准库写的极简 CDP 客户端：真起一个有头 Chrome（窗口立刻最小化）跑一遍
挑战 → 导出 ``cf_clearance`` + UA → 关掉浏览器，之后所有请求带着这串 cookie
走宿主的 curl_cffi。``cf_clearance`` 绑定「客户端 IP + UA」，所以 cookie 与
UA 必须成对使用（一起缓存、一起发送）。

**② 详情页可以**从番号直连**，这是本站最大的便利**（实测）::

    https://supfc2.com/detail/FC2-PPV-4973988/x      → 200 完整详情页
    https://supfc2.com/detail/FC2-PPV-4973988/aaaaa  → 200 同一页
    https://supfc2.com/detail/FC2-PPV-4973988        → 404
    https://supfc2.com/detail/4973988                → 404

也就是说：路径第二段必须是 ``FC2-PPV-<纯数字>``，第三段 slug **内容无所谓但
不能缺**（站点只拿它当 SEO 文本）。于是插件直接用番号拼 URL，**一次请求**就能
拿到全部字段，不需要搜索。不存在的番号返回 404（Laravel 的 Not Found 页）。

**③ 详情页结构**::

    <div class="player-ovl" id="ovl" style="background-image: url(https://storage202000.contents.fc2.com/...png);">
    <h1 class="product-name">标题</h1>
    <ul class="vendor-info list-style-none">
      <li class="ttt"><label>FC2&#039;s ID: </label><span class="detail">4973988</span></li>
      <li class="ttt"><label>Release Date: </label><span class="detail">2026-09-11</span></li>
      <li class="ttt"><label>Maker: </label><a href="/content/maker/18953/...">娘ガチャ</a></li>
      <li class="ttt"><label>Duration: </label><span class="detail">01:07:18</span></li>
      <li class="ttt"><label>Tag: </label><a href="/content/tag/60/...">おっぱい</a> …</li>
      <li class="ttt"><label>Genre: </label><span>UNKNOWN</span></li>
    </ul>
    <div class="mb-4">   ← Movie Description
      正文 … <a href="https://storage…-cdn.contents.fc2.com/…png" title="サンプル画像 (20).png"><img …></a>
    </div>

* **封面**：``div#ovl`` 的 ``style`` 里的 ``url(...)``。注意 ``og:image`` 有
  三个，第一个是站点自己的 logo（``/images/2supfc2.png``），已在黑名单里。
* **信息表**用 label→value 的方式读（``_info_map``），而不是给每个字段一条
  CSS 选择器：label 文本比 DOM 结构稳定。
* **剧照（サンプル画像）**只在正文里，是 ``div.mb-4`` 内指向 FC2 storage
  图片域名的 ``<a href>``。**不是每一部都有**（例如 4322094 就没有带
  ``サンプル画像`` 标题的图，4322094 的正文图 ``title="14.jpg"``）。
  顺序不能信：4973988 出图顺序是 20,28,27,25,16,23…，只有在标题里能解析出
  序号时才按序号排序。
* 有的条目正文里塞了隐藏的 base64 串（``MC5hN2Iz…``），取 plot 时要滤掉。

**④ 搜索只是兜底**：``GET /search?text=<番号>``。命中**唯一**一条时站点直接
301 跳到详情页；多条时留在列表页（``div.product-wrap`` 条目里有番号、日期、
时长、封面）。列表页解析只在直达 404 时才用得上。

已知边界
--------

* 站点只有「Maker」，没有女优字段，所以不产 actors。
* 有些番号（如 3125926 / 4551862）本站没收录 → 直达 404、搜索也搜不到，
  这是**数据缺失**不是插件问题（fc2ppv-db.com 上 3125926 被标 scrapeFailed）。
* 不存在的番号搜索会返回 **500 Server Error**（Laravel 报错页），插件按
  「没找到」处理，不抛异常。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import sys
import time
from pathlib import Path
from typing import ClassVar
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field


# ---------- 请求头 ----------
#
# Cloudflare 除了查 cookie 也看这套导航头；UA 必须与拿到 cf_clearance 时的
# 那个一致（见 _headers）。
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_BROWSER_HEADERS: dict[str, str] = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
              "image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ja;q=0.8,zh-CN;q=0.7",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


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

BASE = "https://supfc2.com"

# 详情页末段的 slug 站点完全不看，但**不能缺**（缺了就是 404）。
# 用一个固定字符串，这样 URL 可以由番号直接拼出来，省掉一次搜索请求。
DETAIL_SLUG = "x"

# 剧照 / 封面都在这个 FC2 自己的 storage 域上
IMAGE_HOST = "https://contents.fc2.com"


# ---------- 配置 ----------
#
# 所有旋钮都是标量（str/int/bool/float），宿主配置面板才能直接编辑。
# 中文标签写在 Field(title=..., description=...) 里：插件设置表单由 JSON Schema
# 渲染，插件专属字段没有内置 i18n 词条，标签取 ``schema.title``、说明取
# ``schema.description``。**字段名保持英文**（宿主的敏感字段脱敏按名字匹配
# ``token`` / ``api_key`` / ``secret``）。


class Supfc2Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # --- 基础 ---
    base_url: str = Field(
        default=BASE,
        title="站点基址",
        description="正常不用改，站长换域名时才需要。结尾不要带斜杠。",
    )
    detail_template: str = Field(
        default="{base}/detail/FC2-PPV-{digits}/" + DETAIL_SLUG,
        title="详情页模板",
        description="本站详情页可以从番号直连：路径第二段必须是 FC2-PPV-<纯数字>，"
        "末段 slug 内容无所谓但不能缺（否则 404）。{base} 是站点基址，{digits} 是番号数字。",
    )
    search_path: str = Field(
        default="/search?text={q}",
        title="站内搜索路径",
        description="只在直达 404 时才用的兜底。{q} 会替换成番号（站点自己的搜索框用 "
        "name=\"text\"，另一个表单用 name=\"q\"，两者都可用）。",
    )
    search_fallback: bool = Field(
        default=True,
        title="直达失败时改用搜索",
        description="直达 URL 返回 404（本站没收录）时，再用站内搜索找一遍，"
        "命中再进详情页。关掉可以省掉一次请求，代价是少量条目抓不到。",
    )

    # --- 解析选择器（都可改，日志会打印每个选择器的命中数）---
    title_selector: str = Field(
        default="h1.product-name::text, h1::text",
        title="标题选择器",
        description="逗号分隔、按顺序尝试。详情页正文标题是 h1.product-name。",
    )
    cover_selector: str = Field(
        default="div#ovl::attr(style), div.player-ovl::attr(style), "
        "meta[property='og:image']::attr(content)",
        title="封面选择器",
        description="封面写在播放器占位层的 background-image 里（插件会自动从 url(...) 抠出来）。"
        "注意 og:image 的第一个值是站点自己的 logo，已被黑名单挡掉。",
    )
    maker_selector: str = Field(
        default="ul.vendor-info a[href*='/content/maker/']::text",
        title="片商选择器",
        description="按 URL 路径匹配而不是 class 名：换皮时路径最不容易变。"
        "取不到时会再用信息表里的 Maker 一项。",
    )
    tags_selector: str = Field(
        default="ul.vendor-info a[href*='/content/tag/']::text",
        title="标签选择器",
        description="按 URL 路径匹配标签链接（本站 Tag 一栏里全是 /content/tag/ 链接）。",
    )
    info_selector: str = Field(
        default="ul.vendor-info li.ttt, li.ttt",
        title="信息表条目选择器",
        description="详情页那张「FC2's ID / Release Date / Maker / Duration / Tag」表。"
        "插件按 label 文本取值（Release Date → 发行日，Duration → 时长），比按 DOM 位置取稳。",
    )
    samples_selector: str = Field(
        default="#product-tab-description div.mb-4 a[href*='contents.fc2.com'], "
        "div.mb-4 a[href*='contents.fc2.com']",
        title="剧照选择器",
        description="剧照是正文里指向 FC2 storage 图片域名的链接。有的作品正文里没有图，"
        "那就是没有剧照（不是选择器错了）。",
    )
    plot_selector: str = Field(
        default="#product-tab-description div.mb-4, div.mb-4",
        title="简介选择器",
        description="「Movie Description」整块。插件会滤掉正文里隐藏的 base64 串。",
    )

    # --- 数据开关 ---
    include_tags: bool = Field(
        default=True,
        title="抓取标签",
        description="从详情页 Tag 一栏抓标签。",
    )
    include_studio: bool = Field(
        default=True,
        title="抓取片商",
        description="从详情页 Maker 一栏抓片商。",
    )
    include_plot: bool = Field(
        default=True,
        title="抓取简介",
        description="从详情页 Movie Description 抓简介正文。",
    )
    include_samples: bool = Field(
        default=True,
        title="抓取剧照",
        description="把正文里的サンプル画像放进 extrafanart（由宿主的 ResourceStore 下载）。",
    )
    drop_maker_tag: bool = Field(
        default=True,
        title="剔除与片商同名的标签",
        description="本站会把片商名也塞进标签里（むすめガチャ 之类），默认剔掉这个重复项。",
    )
    tags_max: int = Field(
        default=30,
        title="标签上限",
        description="最多保留多少个标签。",
    )
    tags_drop: str = Field(
        default="unknown,hd,video",
        title="剔除的标签",
        description="要剔除的标签，逗号分隔（大小写不敏感）。默认剔除 Genre 一栏的 UNKNOWN 占位值。",
    )
    samples_max: int = Field(
        default=30,
        title="剧照上限",
        description="最多保留多少张剧照。",
    )
    plot_max: int = Field(
        default=1200,
        title="简介字数上限",
        description="超过就截断。",
    )
    cover_allow_gif: bool = Field(
        default=True,
        title="允许 GIF 封面",
        description="允许 GIF 当封面。装饰性 GIF 已被 logo/banner 等黑名单拦掉。",
    )

    # --- 抓取 ---
    request_retries: int = Field(
        default=2,
        title="重试次数",
        description="额外的重试次数（总请求数 = 重试次数 + 1）。只对网络错误 / 5xx / 429 生效，404 不重试。",
    )
    request_retry_delay: float = Field(
        default=2.0,
        title="重试等待秒数",
        description="首次重试前的等待秒数，之后每次线性递增。",
    )

    # --- Cloudflare 过挑战（本站必开，否则一条都抓不到）---
    browser_fallback: bool = Field(
        default=True,
        title="被 Cloudflare 拦时自动渲染",
        description="**本站在 Cloudflare 托管挑战后面**，纯 HTTP 客户端一律 403。"
        "开启后撞挑战时会调渲染后端（solver/camofox）渲染目标页并直接取回 HTML。"
        "关掉的话只能靠下面手填 cookie。",
    )
    render_backend: str = Field(
        default="solver",
        title="渲染后端",
        description="solver=FlareSolverr 兼容服务优先、camofox 自动兜底；camofox=只用 camofox 渲染。",
    )
    solver_url: str = Field(
        default="http://127.0.0.1:8191",
        title="solver 服务地址",
        description="FlareSolverr 兼容服务的 /v1 地址；与 amane 同机时保持默认。",
    )
    solver_session: str = Field(
        default="",
        title="solver 会话名",
        description="FlareSolverr 持久会话 ID。⚠ 实测 TRAWL v1.12 的 session 会 Scrape deadline "
        "exceeded，保持留空走无会话模式（每次新起实例）。",
    )
    browser_path: str = Field(
        default="",
        title="浏览器路径",
        description="留空自动找 Chrome，其次 Edge。填绝对路径可指定，例如 "
        "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    )
    browser_headless: bool = Field(
        default=False,
        title="浏览器无头模式",
        description="**建议保持关闭**：实测无头模式过不了 Cloudflare（即使换了 UA、"
        "注入反自动化脚本），有头模式 + 窗口最小化才稳。",
    )
    browser_proxy: str = Field(
        default="",
        title="浏览器代理",
        description="留空 = 用系统代理（通常就是你 Clash 的混合端口）。"
        "如果浏览器直连不通、系统又没设代理，就在这里填，例如 http://127.0.0.1:7892。",
    )
    challenge_timeout: float = Field(
        default=45.0,
        title="过挑战超时秒数",
        description="等 Cloudflare 挑战自动过关的最长秒数，超过就放弃并报错。",
    )
    session_ttl: int = Field(
        default=1500,
        title="cookie 缓存秒数",
        description="cf_clearance 的有效期。到期后下一次抓取会自动再开一次浏览器。",
    )
    cookie: str = Field(
        default="",
        title="手工 cookie（可选）",
        description="填了就优先用它，形如 cf_clearance=xxxx。"
        "注意 cf_clearance 与「客户端 IP + 浏览器 UA」绑定，所以通常要连下面 UA 一起填。",
    )
    user_agent: str = Field(
        default="",
        title="手工 User-Agent（可选）",
        description="配合上面的 cookie 一起用。留空时用浏览器自动拿到的 UA，"
        "再留空则用内置的 Chrome UA。",
    )
    browser_profile: str = Field(
        default="",
        title="浏览器 profile 目录",
        description="留空 = 插件数据目录下的 browser-profile。"
        "换个目录等于换一个干净的浏览器身份（挑战过不去时可以试试）。",
    )

    # --- 诊断 ---
    debug_dump: bool = Field(
        default=True,
        title="写调试日志",
        description="把每一步写进插件数据目录下的 debug/debug.log —— 排查问题先看这个文件。",
    )
    debug_save_pages: bool = Field(
        default=True,
        title="保存抓到的页面",
        description="把搜索页 / 详情页落盘到 debug 目录（按番号命名，重复运行覆盖）。",
    )
    report_misses: bool = Field(
        default=True,
        title="找不到时报错",
        description="找不到时抛出带原因的错误而不是静默返回空。稳定后想减少日志噪音可以关。",
    )


# ---------- 纯函数 helpers（无网络依赖，便于 selftest）----------


# 验证码 / 反爬拦截页的特征。宿主的 classify_block() 只认很少几个特征，
# 所以插件必须自己再查一遍——这是唯一能看到响应正文的一层。
#
# 注意：**别把 "challenge-platform" 当特征**！挑战页里有它，但正常页面也会被
# Cloudflare 塞一段 /cdn-cgi/challenge-platform/scripts/jsd/main.js（JSD 检测脚本），
# 拿它当判据会把正常页面误判成拦截页。
_CHALLENGE_MARKERS: tuple[str, ...] = (
    "select all squares containing",
    "/assets/anomaly/",
    "bots use",
    "verification required",
    "verify you are human",
    "i'm not a robot",
    "g-recaptcha",
    "recaptcha/api.js",
    "hcaptcha.com",
    "altcha",
    "cf-chl-",
    "just a moment",
    "请稍候",
    "challenges.cloudflare.com",
    "enable javascript and cookies to continue",
    "attention required! | cloudflare",
    "error 1020",
    "error 1015",
    "error 1034",
    "you have been blocked",
    "unusual traffic",
    "automated queries",
    "our systems have detected",
    "captcha-delivery.com",
)


def _is_challenge(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in _CHALLENGE_MARKERS)


# 明显不是封面的图片：站点 logo / favicon / 广告条 / 占位图。
# 本站 og:image 的第一个值是 http://supfc2.com/images/2supfc2.png（站点自己的
# 分享图），所以要把站点自身 /images/ 路径也列进来。
_BAD_IMAGE_MARKERS: tuple[str, ...] = (
    "favicon",
    "logo",
    "banner",
    "spacer",
    "blank.",
    "/pixel",
    "pixel.",
    "/ads/",
    "/assets/",
    "data:image/",
    "placeholder",
    "2supfc2",
    "/images/2supfc2",
    "no-thumbnail",
)


def _is_bad_image(url: str, allow_gif: bool = True) -> bool:
    """黑名单在前：先用路径特征剔除装饰图/占位图，再看 GIF。

    早期版本无条件拒绝 ``.gif``，结果把真实 GIF 封面一起误杀；装饰性 GIF
    其实早就被 ``/assets/`` 之类的 marker 拦掉了，不需要靠扩展名。
    """
    low = (url or "").lower()
    if not low or low.startswith("data:"):
        return True
    if any(marker in low for marker in _BAD_IMAGE_MARKERS):
        return True
    if low.endswith(".gif") or low.endswith(".svg"):
        return not allow_gif
    return False


_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")


def _looks_like_image(url: str) -> bool:
    low = (url or "").lower().split("?")[0].split("#")[0]
    return any(low.endswith(ext) for ext in _IMAGE_EXTS)


# 正文里混着两种写法：直接指向 storage 的原图，以及
# ``//contents-thumbnail2.fc2.com/w1280/storage….contents.fc2.com/file/…png``
# （FC2 自己的缩略图服务放大到 1280）。后者缺协议头，交给宿主的
# ResourceStore 会下载失败，所以统一还原成**原图**并补全 https。
_THUMB_WRAP_RE = re.compile(
    r"^(?:https?:)?//contents-thumbnail2\.fc2\.com/w\d+/(?:https?://)?(.+)$", re.I
)


def _canonical_image_url(url: str) -> str:
    """``//host/a.png`` → ``https://host/a.png``；缩略图包装 → 原图地址。"""
    text = (url or "").strip()
    if not text:
        return ""
    m = _THUMB_WRAP_RE.match(text)
    if m:
        text = m.group(1)
    if text.startswith("//"):
        return "https:" + text
    if text and not text.lower().startswith(("http://", "https://")):
        return "https://" + text.lstrip("/")
    return text


_PSEUDO_RE = re.compile(r"::(?:text|attr\([^)]*\))\s*$")


def _bare(selector: str) -> str:
    """剥掉末尾的 ``::text`` / ``::attr(...)``，由调用方决定取什么。"""
    return _PSEUDO_RE.sub("", selector.strip()).strip()


def _has_pseudo(selector: str) -> bool:
    return bool(_PSEUDO_RE.search(selector.strip()))


def _split_selectors(selector: str) -> list[str]:
    return [part.strip() for part in (selector or "").split(",") if part.strip()]


def _text_exprs(selector: str) -> list[str]:
    """把选择器展开成"取文本"的写法。

    ``h1 a::text`` 这种自带伪元素的写法原样使用；否则退化成 ``::text``、
    ``后代文本``、``::attr(title)`` 三种写法——``<h1><a>标题</a></h1>``
    用 ``h1::text`` 是取不到的。
    """
    if _has_pseudo(selector):
        return [selector]
    base = _bare(selector)
    return [f"{base}::text", f"{base} ::text", f"{base}::attr(title)"]


def _safe_css(sel, expr: str) -> list[str]:
    try:
        return sel.css(expr).getall()
    except Exception:  # noqa: BLE001 - 用户粘贴的坏选择器不能让插件崩
        return []


def _first_text(sel, selector: str) -> str | None:
    for part in _split_selectors(selector):
        for expr in _text_exprs(part):
            for value in _safe_css(sel, expr):
                value = (value or "").strip()
                if value:
                    return _squash(value)
    return None


_STYLE_URL_RE = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", re.I)


def _extract_style_url(value: str) -> str:
    """``background-image: url(https://x/y.jpg);`` → ``https://x/y.jpg``。

    本站封面就写在播放器占位层 ``div#ovl`` 的 ``style`` 里，所以取到
    ``::attr(style)`` 之后必须再过一道这个。
    """
    text = (value or "").strip()
    if "url(" not in text.lower():
        return text
    match = _STYLE_URL_RE.search(text)
    return match.group(1).strip() if match else ""


_COVER_ATTRS = ("data-original", "data-src", "src", "content")


def _first_image_source(sel, selector: str, allow_gif: bool = True) -> str | None:
    """逐个选择器、逐个候选属性找第一张合格图片。"""
    for part in _split_selectors(selector):
        if _has_pseudo(part):
            for value in _safe_css(sel, part):
                value = _canonical_image_url(_extract_style_url(value))
                if value and _looks_like_image(value) and not _is_bad_image(value, allow_gif):
                    return value
            continue
        base = _bare(part)
        for attr in _COVER_ATTRS:
            for value in _safe_css(sel, f"{base}::attr({attr})"):
                value = _canonical_image_url(_extract_style_url(value))
                if value and _looks_like_image(value) and not _is_bad_image(value, allow_gif):
                    return value
    return None


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _unique(values) -> list[str]:
    out: list[str] = []
    for value in values:
        value = (value or "").strip()
        if value and value not in out:
            out.append(value)
    return out


# ---------- 番号 ----------

# FC2 系列番号：FC2-PPV-4981113 / FC2PPV 4981113 / FC2 4981113 / 纯数字
_FC2_RE = re.compile(r"^FC2(?:[-_\s]?PPV)?[-_\s]*(\d{4,9})$", re.I)
_DIGITS_RE = re.compile(r"^\s*(\d{4,9})\s*$")


def _fc2_digits(number: str) -> str | None:
    """``FC2-PPV-4981113`` / ``FC2 4981113`` / ``4981113`` → ``"4981113"``。

    纯数字也算：amane 的 FC2 路由虽然通常给 ``FC2-3125926``，但手工刮削、
    文件名解析都可能只给出数字。
    """
    text = (number or "").strip()
    m = _FC2_RE.match(text)
    if m:
        return m.group(1)
    m = _DIGITS_RE.match(text)
    return m.group(1) if m else None


def _canonical(digits: str) -> str:
    return f"FC2-PPV-{digits}"


def _safe_name(number: str) -> str:
    return re.sub(r"[^0-9A-Za-z._-]", "_", number or "") or "unknown"


# ---------- 日期 / 时长 ----------

_DATE_RE = re.compile(r"(\d{4})[-/\.](\d{1,2})[-/\.](\d{1,2})")


def _norm_date(raw: str) -> str | None:
    m = _DATE_RE.search(raw or "")
    if not m:
        return None
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


_TIME_LEN_RE = re.compile(
    r"(?:runtime|duration|length|収録時間|再生時間|时长|時間)?\s*[:：]?\s*"
    r"(?:(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?|(\d{1,3})\s*(?:min|分|mins|minutes?))",
    re.I,
)


def _parse_runtime_minutes(text: str) -> int | None:
    """``01:07:18`` / ``78:04`` / ``118 min`` / ``118分`` → 分钟。

    与 supjav 版本不同：这里允许**不带** ``Duration:`` 前缀，因为调用方传进来的
    已经是信息表里那个值本身（``01:07:18``）。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    m = _TIME_LEN_RE.search(raw)
    if not m:
        return None
    if m.group(4):
        minutes = int(m.group(4))
        return minutes if 0 < minutes < 1000 else None
    h = int(m.group(1) or 0)
    mi = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    if m.group(3) is not None:  # H:MM:SS
        total = h * 3600 + mi * 60 + s
    else:  # MM:SS
        total = h * 60 + mi
    minutes = round(total / 60)
    return minutes if 0 < minutes < 1000 else None


# ---------- 信息表（label → 值）----------

_LABEL_KEY_RE = re.compile(r"[^a-z0-9]+")


def _label_key(label: str) -> str:
    """``Release Date:`` → ``releasedate``（信息表按它匹配，换语言也不怕）。"""
    return _LABEL_KEY_RE.sub("", (label or "").lower())


def _info_map(sel, selector: str) -> dict[str, list[str]]:
    """把详情页那张信息表读成 ``{labelkey: [值...]}``。

    本站的表是 ``<li class="ttt"><label>Release Date: </label><span class="detail">
    2026-09-11</span></li>``。按 label 文本取值比按 DOM 位置稳：换主题、插一行
    新字段都不会错位。
    """
    out: dict[str, list[str]] = {}
    for part in _split_selectors(selector):
        for node in _safe_nodes(sel, part):
            labels = [t for t in _safe_css(node, "label::text") if t.strip()]
            key = _label_key(_squash(" ".join(labels)))
            if not key:
                continue
            values: list[str] = []
            for expr in ("span.detail::text", "span::text", "a::text"):
                for value in _safe_css(node, expr):
                    value = _squash(value)
                    if value:
                        values.append(value)
            if key not in out:
                out[key] = values
            else:
                for value in values:
                    if value not in out[key]:
                        out[key].append(value)
    return out


def _safe_nodes(sel, expr: str) -> list:
    try:
        return list(sel.css(expr))
    except Exception:  # noqa: BLE001
        return []


# ---------- 剧照 ----------

_SAMPLE_INDEX_RE = re.compile(r"(\d+)")


def _sample_index(title: str) -> int | None:
    """``サンプル画像 (20).png`` → 20；``14.jpg`` → 14；没有数字返回 None。"""
    m = _SAMPLE_INDEX_RE.search((title or "").strip())
    return int(m.group(1)) if m else None


def _sample_urls(sel, selector: str, limit: int) -> list[str]:
    """正文里指向图片的链接 → 剧照列表。

    顺序不能信：实测 4973988 的出图顺序是 20,28,27,25,…,3,10,8,7（全乱的），
    所以**每项都能解析出序号时才按序号排**（sort 稳定，同序保持原序）；正文里
    混着没有 title 的图时就不能排了，保持文档顺序。

    URL 也要归一化：正文里同时有 ``//contents-thumbnail2.fc2.com/w1280/…``
    这种缺协议头的包装地址，不补全 https 宿主下载不了。
    """
    urls: list[str] = []
    index: dict[str, int | None] = {}
    for part in _split_selectors(selector):
        for node in _safe_nodes(sel, _bare(part)):
            href = _canonical_image_url(node.attrib.get("href") or "")
            if not href or not _looks_like_image(href) or _is_bad_image(href):
                continue
            if href in index:
                continue
            index[href] = _sample_index(node.attrib.get("title") or "")
            urls.append(href)
        if urls:
            break
    if len(urls) > 1 and all(index.get(u) is not None for u in urls):
        urls.sort(key=lambda u: index.get(u) or 0)
    return urls[: max(0, limit)]


# ---------- 简介 ----------

# 正文里被塞进来的隐藏 base64 串（站点防盗链的痕迹），取简介时要滤掉。
_PLOT_JUNK_RE = re.compile(r"^[A-Za-z0-9+/]{16,}={0,2}$")


def _plot_text(sel, selector: str, limit: int) -> str | None:
    for part in _split_selectors(selector):
        base = _bare(part)
        chunks: list[str] = []
        for value in _safe_css(sel, f"{base} ::text"):
            text = (value or "").strip()
            if not text or _PLOT_JUNK_RE.match(text):
                continue
            chunks.append(_squash(text))
        if chunks:
            plot = _squash(" ".join(chunks))
            return plot[:limit] if limit > 0 else plot
    return None


def _metadata_field_names() -> set[str]:
    """探测宿主 MediaMetadata 支持哪些字段（兼容 pydantic v1 / v2 与旧版 amane）。

    ``extrafanart`` 在新版 SDK 里有，老版本没有。少了字段时跳过赋值，绝不因
    缺字段而崩。
    """
    try:
        fields = getattr(MediaMetadata, "model_fields", None)  # pydantic v2
        if callable(fields) or fields is None:
            fields = getattr(MediaMetadata, "__fields__", {})  # pydantic v1
        return set(fields.keys())
    except Exception:  # noqa: BLE001
        return set()


# ---------- 提供器 ----------


class Supfc2Provider(FilmSourceProvider):
    """番号直连详情页 →（404 时）站内搜索兜底。"""

    def __init__(self, context: PluginContext, config: Supfc2Config) -> None:
        self._http = context.http_client
        self._web: WebClient = context.web_client
        self._config = config
        self._data_dir = Path(context.data_dir)
        self._debug_dir = self._data_dir / "debug"
        # Cloudflare 会话（cf_clearance + 拿它时用的 UA），内存 + 磁盘各存一份
        self._session: dict | None = None
        self._session_lock: asyncio.Lock | None = None

    # ---------- 主流程 ----------

    async def fetch(
        self,
        query: SearchQuery,
        options: FetchOptions | None = None,
    ) -> MediaMetadata | None:
        number = (query.number or "").strip()
        if not number:
            self._log("跳过：查询里没有番号")
            return None
        digits = _fc2_digits(number)
        if not digits:
            self._log(f"跳过：{number} 不是 FC2 番号（本站只收录 FC2-PPV-<数字>）")
            return None
        self._log(f"=== 开始 {number} digits={digits} data_dir={self._data_dir}")

        notes: list[str] = []

        # 1) 直达详情页（本站可以由番号直接拼 URL，这是最快的路径）
        detail_url = self._detail_url(digits)
        self._log(f"直达详情页：{detail_url}")
        meta = await self._fetch_detail(digits, detail_url, notes, "direct")
        if meta is not None:
            return meta

        # 2) 兜底：站内搜索（站点没收录 / 直达 404 时才走）
        if self._config.search_fallback:
            found = await self._discover(digits, notes)
            for url in found[:3]:
                if url == detail_url:
                    continue
                self._log(f"搜索命中，进详情页：{url}")
                meta = await self._fetch_detail(digits, url, notes, "search")
                if meta is not None:
                    return meta

        return self._miss(number, notes or ["直达 404，站内搜索也没有命中"])

    # ---------- 详情页 ----------

    async def _fetch_detail(
        self,
        digits: str,
        url: str,
        notes: list[str],
        stage: str,
    ) -> MediaMetadata | None:
        text, err = await self._get(url)
        if err:
            notes.append(f"{stage} {url} 抓取失败：{err}")
            return None
        if not text:
            notes.append(f"{stage} {url} 空响应")
            return None
        if _is_challenge(text):
            notes.append(f"{stage} {url} 撞到人机验证/反爬页")
            return None
        if self._config.debug_save_pages:
            self._dump(f"{_safe_name(digits)}.{stage}.html", text)
        if "vendor-info" not in text and "product-name" not in text:
            notes.append(f"{stage} {url} 不是详情页（站点可能改版）")
            return None
        return self._parse(digits, url, text, notes)

    def _parse(
        self,
        digits: str,
        url: str,
        html: str,
        notes: list[str],
    ) -> MediaMetadata | None:
        from parsel import Selector

        sel = Selector(text=html)
        cfg = self._config
        self._log_selectors(sel)

        info = _info_map(sel, cfg.info_selector)
        self._log("信息表: " + ", ".join(f"{k}={v[:2]}" for k, v in info.items()))

        # 站点自己写的 ID 与我们要的番号必须一致，避免拿到「同号不同片」
        page_id = (info.get("fc2sid") or [""])[0]
        id_digits = _fc2_digits(page_id) or ""
        if id_digits and id_digits.lstrip("0") != digits.lstrip("0"):
            notes.append(f"详情页番号不符：页面 {page_id} ≠ 目标 {digits}")
            self._log(f"番号不符，放弃：{page_id} != {digits}")
            return None

        title = _first_text(sel, cfg.title_selector)
        cover = _first_image_source(sel, cfg.cover_selector, cfg.cover_allow_gif)

        release = None
        for key in ("releasedate", "release", "date"):
            for value in info.get(key) or []:
                release = _norm_date(value)
                if release:
                    break
            if release:
                break

        runtime = None
        for key in ("duration", "runtime", "length"):
            for value in info.get(key) or []:
                runtime = _parse_runtime_minutes(value)
                if runtime:
                    break
            if runtime:
                break

        studio = None
        if cfg.include_studio:
            studio = _first_text(sel, cfg.maker_selector)
            if not studio:
                maker = info.get("maker") or []
                studio = maker[0] if maker else None

        tags: list[str] = []
        if cfg.include_tags:
            tags = _unique(_safe_css(sel, cfg.tags_selector))
            drop = {t.strip().lower() for t in (cfg.tags_drop or "").split(",") if t.strip()}
            if cfg.drop_maker_tag and studio:
                drop.add(studio.strip().lower())
            tags = [t for t in tags if t.strip().lower() not in drop][: max(0, cfg.tags_max)]

        samples: list[str] = []
        if cfg.include_samples:
            samples = _sample_urls(sel, cfg.samples_selector, cfg.samples_max)

        plot = None
        if cfg.include_plot:
            plot = _plot_text(sel, cfg.plot_selector, cfg.plot_max)

        self._log(
            f"解析结果: title={'有' if title else '无'} cover={'有' if cover else '无'} "
            f"release={release} runtime={runtime} studio={studio} "
            f"tags={len(tags)} samples={len(samples)} plot={'有' if plot else '无'}"
        )

        if not any([title, cover, release, runtime, studio, tags, samples, plot]):
            notes.append(f"{url} 页面解析不出任何字段（选择器可能失效）")
            return None

        fields = _metadata_field_names()
        kwargs: dict[str, object] = {
            "number": _canonical(digits),
            "title": title,
            "release": release,
            "runtime": runtime,
            "studio": studio,
            "tags": tags,
            "plot": plot,
            "source_url": url,
            "external_id": digits,
        }
        if cover:
            if "poster_urls" in fields:
                kwargs["poster_urls"] = [cover]
            if "thumb_urls" in fields:
                kwargs["thumb_urls"] = [cover]
        if samples and "extrafanart" in fields:
            kwargs["extrafanart"] = samples
        return MediaMetadata(**kwargs)

    # ---------- 发现（兜底）----------

    async def _discover(self, digits: str, notes: list[str]) -> list[str]:
        from parsel import Selector

        url = self._search_url(digits)
        text, err = await self._get(url)
        if err:
            notes.append(f"站内搜索失败：{err}")
            return []
        if self._config.debug_save_pages:
            self._dump(f"{_safe_name(digits)}.search.html", text)
        if _is_challenge(text):
            notes.append("站内搜索撞到人机验证/反爬页")
            return []
        sel = Selector(text=text)
        wanted = re.compile(r"/detail/FC2-PPV-0*" + digits + r"(?![0-9])", re.I)
        found: list[str] = []
        for href in _safe_css(sel, "a::attr(href)"):
            if wanted.search(href or ""):
                if href not in found:
                    found.append(href)
        self._log(f"站内搜索 {url}: 命中 {len(found)} 条详情页链接")
        if not found:
            notes.append(f"站内搜索没找到 FC2-PPV-{digits}")
        return found

    def _detail_url(self, digits: str) -> str:
        base = self._config.base_url.rstrip("/")
        template = self._config.detail_template or "{base}/detail/FC2-PPV-{digits}/x"
        return template.replace("{base}", base).replace("{digits}", digits)

    def _search_url(self, query: str) -> str:
        base = self._config.base_url.rstrip("/")
        path = (self._config.search_path or "/search?text={q}").strip()
        if not path.startswith("/"):
            path = "/" + path
        return (base + path).replace("{q}", quote(query))

    # ---------- 网络 ----------

    async def _get(self, url: str) -> tuple[str | None, str | None]:
        """带退避重试的 GET。

        404 / 500 不重试（确定无此番号）。**撞上 Cloudflare 挑战时会先过一次
        挑战（起本机浏览器拿 cf_clearance）再重试**，且这次过挑战不算重试次数。
        """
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
                    url,
                    headers=self._headers(),
                    cookies=self._cookie_dict(),
                )
                if text and not _is_challenge(text):
                    return text, None
                if text:
                    challenged = True
                    last_err = "Cloudflare 挑战页（HTTP 200，但正文是挑战页）"
                else:
                    last_err = "空响应"
            except SourceError as exc:
                status = getattr(exc, "http_status", None)
                reason = getattr(getattr(exc, "reason", None), "value", str(exc))
                if status in (404, 500):
                    return None, f"HTTP {status}：{url}"
                if reason in ("cloudflare_challenge", "cloudflare_blocked") or status == 403:
                    challenged = True
                last_err = f"HTTP {status or '-'} {reason}"
            except Exception as exc:  # noqa: BLE001 - 任何异常都要落到诊断里
                last_err = f"{type(exc).__name__}: {exc}"

            if challenged and refresh_left > 0:
                refresh_left -= 1
                # clearance 绑 TLS 指纹、无法 HTTP 复用（solver.fd2ppv 实测），
                # 所以过挑战的正确姿势是「渲染目标页直接拿 HTML」。
                html = await self._render_page(url)
                if html:
                    self._log(f"渲染兜底取回页面：{url}")
                    return html, None
                last_err = f"{last_err}（Cloudflare 拦截，渲染兜底也没拿到）"

            if index < attempts:
                self._log(f"抓取失败（{last_err}），{delay:.1f}s 后重试（{index}/"
                          f"{attempts - 1}）")
                await asyncio.sleep(delay)
                delay += self._config.request_retry_delay
        return None, last_err

    # ---------- Cloudflare 会话（cf_clearance + 配套 UA）----------
    #
    # 本站整站在 Cloudflare 托管挑战后面：纯 HTTP 客户端拿到的永远是
    # ``cType: 'managed'`` 的挑战页。唯一稳定的过法是「真浏览器跑一遍 JS」，
    # 所以这里起一次有头 Chrome（立刻最小化）→ 导出 cookie → 关掉，
    # 之后所有请求都带着这串 cookie 走宿主的普通 HTTP 客户端。
    #
    # cf_clearance 与「客户端 IP + 浏览器 UA」绑定，所以 cookie 和 UA 必须成对用，
    # 这也是为什么 UA 也一起缓存、而不是写死一个常量。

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
        ua = (session.get("user_agent") or self._config.user_agent.strip() or _DEFAULT_UA)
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

    async def _render_page(self, url: str) -> str | None:
        """solver/camofox 渲染目标页，直接返回可解析的 HTML。

        supfc2 全站在 Cloudflare 托管挑战后面，HTTP 直连永远 403；clearance
        又绑 TLS 指纹无法复用，所以唯一的路是「渲染页 → 直接解析渲染 DOM」。
        """
        if not self._config.browser_fallback:
            return None
        if self._session_lock is None:
            self._session_lock = asyncio.Lock()
        async with self._session_lock:
            self._log(f"Cloudflare 拦截：调渲染后端取页面（{url}）")
            try:
                result = await asyncio.to_thread(
                    browser_fetch,
                    url,
                    profile_dir=self._browser_profile_dir(),
                    browser_path=(self._config.browser_path or "").strip() or None,
                    headless=self._config.browser_headless,
                    proxy=(self._config.browser_proxy or "").strip() or None,
                    challenge_timeout=self._config.challenge_timeout,
                    log_path=self._debug_dir / "render.log",
                    render_backend=(self._config.render_backend or "solver").strip(),
                    solver_url=(self._config.solver_url or "").strip(),
                    solver_session=(self._config.solver_session or "").strip(),
                )
            except Exception as exc:  # noqa: BLE001 - 渲染服务不可达也要给出原因
                self._log(f"渲染失败：{type(exc).__name__}: {exc}")
                if self._config.debug_save_pages:
                    self._dump("cloudflare.error.txt", f"{type(exc).__name__}: {exc}\n")
                return None
            for line in result.get("diag") or []:
                self._log(f"  渲染诊断 {line}")
            html = result.get("html") or ""
            if html and not _is_challenge(html):
                return html
            if self._config.debug_save_pages and result.get("raw_html"):
                self._dump("cloudflare.last.html", result["raw_html"])
            self._log("渲染后端没拿到有效页面（仍是挑战页/空）")
            return None

    # ---------- 诊断 ----------
    # ---------- 诊断 ----------

    def _miss(self, number: str, notes: list[str]):
        detail = "; ".join(notes) if notes else "没有任何可用来源"
        self._log(f"未命中 {number}：{detail}")
        if self._config.report_misses:
            raise SourceError(FailureReason.NO_USABLE_METADATA, detail=f"supfc2: {detail}")
        return None

    def _log_selectors(self, sel) -> None:
        """打印每个选择器的命中数——站点换皮时这是最快的定位方式。"""
        cfg = self._config
        parts = []
        for name, selector in (
            ("title", cfg.title_selector),
            ("cover", cfg.cover_selector),
            ("info", cfg.info_selector),
            ("maker", cfg.maker_selector),
            ("tags", cfg.tags_selector),
            ("samples", cfg.samples_selector),
            ("plot", cfg.plot_selector),
        ):
            counts = []
            for part in _split_selectors(selector)[:3]:
                try:
                    n = len(sel.css(part))
                except Exception:  # noqa: BLE001
                    n = -1
                counts.append(f"{part}={n}")
            parts.append(f"{name}[{', '.join(counts)}]")
        self._log("选择器命中: " + "  ".join(parts))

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


# ---------- 入口 ----------


class Plugin(FilmSourcePlugin):
    """放在 ``{数据目录}/plugins/sources/solver.supfc2/`` 下的 plugin.py 必须导出此类。"""

    config_model: ClassVar[type[BaseModel]] = Supfc2Config

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="solver.supfc2",
            name="supfc2.com (FC2 素人片库)",
            version="0.3.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            # 本站只收录 FC2。**想接到别的路由就改这一行**：没声明的类型在路由
            # 选择器里根本选不到这个源（就是那个「网站能搜 FC2，插件却加不进
            # FC2 路由」的问题）。
            content_types=frozenset({"fc2"}),
            metadata_fields=frozenset(
                {
                    "title",
                    "tags",
                    "release",
                    "runtime",
                    "studio",
                    "plot",
                    "poster_urls",
                    "thumb_urls",
                    "extrafanart",
                    "source_url",
                }
            ),
            urls=(BASE, IMAGE_HOST),
            rate_limit=1.0,
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        if not isinstance(config, Supfc2Config):
            raise TypeError("unexpected config type")
        return Supfc2Provider(context, config)


# ============================================================================
#  camofox 桥接：替换原来的「内置极简 CDP 客户端」
#
#  原版插件自己拉起本机 Chrome/Edge（socket + 手写 WebSocket 帧），在 Armbian
#  的 amane 容器里根本起不来（只找 Windows 路径 / PATH 里的 chrome），所以
#  浏览器兜底是死代码。这里改成调用同机已部署的 camofox-browser 服务：
#
#    POST /tabs                       建标签并导航（Camoufox 反检测内核）
#    POST /tabs/:id/evaluate          取 DOM / UA / 页面内探测
#    POST /tabs/:id/navigate|wait     同标签跳转与等就绪
#    GET  /sessions/:u/storage_state  导出 cookie（需 Bearer API key）
#    POST /sessions/:u/cookies        注入登录 cookie（需 Bearer API key）
#    DELETE /tabs/:id                 关标签
#
#  对外仍暴露与原来完全相同的两个函数签名（browser_fetch / browser_auth_fetch）
#  与返回字段，所以插件主体（解析器 / 会话门 / 缓存）一行都不用改。
#
#  与旧实现的差异（有意为之）：
#   * 参数 profile_dir / browser_path / headless / minimize / stealth 全部被忽略，
#     camofox 自己管浏览器进程、profile 持久化与反检测；这些参数只为签名兼容。
#   * proxy 同样忽略：camofox 是整机一份代理配置（PROXY_HOST/PORT 环境变量）。
#   * 页面一直停在挑战页时返回 cookies=[]：没过盾拿到的 cf_clearance 是废票，
#     交回去只会让插件白重试一轮。
# ============================================================================

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_LOG = logging.getLogger(__name__)

# 每个插件一个 camofox 会话（userId / sessionKey），构建时按插件 ID 注入
_USER = "solver.supfc2"
_DEFAULT_URL = "http://127.0.0.1:9377"

# 挑战页判定：命中任意一条即认为还是盾页
_BLOCK_MARKERS = (
    "just a moment",
    "checking your browser",
    "cf-challenge",
    "cf_chl_opt",
    "challenge-platform",
    "verify you are human",
    "enable javascript and cookies to continue",
    "请稍候",
    "正在进行安全验证",
)

# 详情/列表页最短长度：盾页通常只有几 KB
_MIN_REAL_HTML = 8000

# 是否已把配置 cookie 注入过 camofox 会话（进程级，一次就够）
_cookies_imported = False


# ---------------------------------------------------------------- 配置


def _camofox_url() -> str:
    return (os.environ.get("CAMOFOX_URL") or _DEFAULT_URL).rstrip("/")


def _camofox_key() -> str:
    """camofox API 密钥（导出 storage_state / 注入 cookie 用）。

    解析顺序：环境变量 → 同机 /opt/camofox/camofox.env → amane 数据目录下的
    ``camofox.key``（容器里读不到宿主机 /opt，所以推荐把密钥放这儿）。
    """
    key = (os.environ.get("CAMOFOX_API_KEY") or "").strip()
    if key:
        return key
    candidates = ["/opt/camofox/camofox.env"]
    try:
        # {data_dir}/plugins/sources/<插件>/plugin.py → {data_dir}
        data_root = Path(__file__).resolve().parents[3]
        candidates.append(str(data_root / "camofox.key"))
    except Exception:  # noqa: BLE001
        pass
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if line.startswith("CAMOFOX_API_KEY="):
                        return line.split("=", 1)[1].strip()
                    if not line.startswith("#") and "=" not in line and len(line) > 8:
                        return line  # camofox.key 直接一行密钥
        except OSError:
            continue
    return ""


# ---------------------------------------------------------------- HTTP


def _api(method: str, path: str, payload: dict | None = None, *, auth: bool = False, timeout: float = 180.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(_camofox_url() + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if auth:
        request.add_header("Authorization", f"Bearer {_camofox_key()}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8", "replace")
    return json.loads(body or "{}")


def _evaluate(tab_id: str, expression: str, *, timeout: float = 60.0):
    data = _api(
        "POST",
        f"/tabs/{tab_id}/evaluate",
        {"userId": _USER, "expression": expression},
        timeout=timeout,
    )
    if data.get("ok") is False:
        raise RuntimeError(f"camofox evaluate 失败: {data.get('error')}")
    return data.get("result")


def _close_tab(tab_id: str) -> None:
    try:
        _api("DELETE", f"/tabs/{tab_id}?userId={urllib.parse.quote_plus(_USER)}", timeout=30)
    except Exception as exc:  # noqa: BLE001  关不掉也不影响结果，camofox 会空闲回收
        _LOG.debug("camofox close_tab ignored: %s", exc)


# ---------------------------------------------------------------- 工具


def looks_blocked(html: str) -> bool:
    """页面是否仍停在反爬/挑战页。

    判定口径用插件主体的 ``_is_challenge``（标记集最全）。大页面豁免条件修正：
    CF 挑战页的变量名是 ``window._cf_chl_opt``（单下划线）——旧版写成
    ``__cf_chl_opt``（双下划线）永远匹配不到，导致大挑战页被误判成正常页面。
    """
    if not html:
        return True
    if len(html) > 20000 and "_cf_chl_opt" not in html[:4000].lower():
        # 正常大页面里出现 "just a moment" 也不会是盾页
        return False
    return _is_challenge(html)


def find_browser(explicit: str | None = None) -> str | None:
    """已无意义（浏览器在 camofox 容器里），保留给旧代码调用。"""
    return "camofox:" + _camofox_url()


def _cookies_from_state(state: dict, host: str) -> list[dict]:
    """从 storage_state 里筛出该站点可用的 cookie。"""
    out: list[dict] = []
    suffix = "." + host.lstrip(".") if host else ""
    for cookie in state.get("cookies") or []:
        domain = (cookie.get("domain") or "").lstrip(".")
        if not domain:
            continue
        if host and not (host == domain or host.endswith("." + domain) or (suffix and domain.endswith(suffix))):
            continue
        item = {"name": cookie.get("name"), "value": cookie.get("value"), "domain": cookie.get("domain")}
        for field in ("path", "expires", "httpOnly", "secure", "sameSite"):
            if cookie.get(field) is not None:
                item[field] = cookie[field]
        out.append(item)
    return out


def _cookie_header(cookies: list[dict]) -> str:
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name"))


def _import_cookies(raw: str, host: str) -> int:
    """把配置里粘贴的 cookie（Cookie 请求头 / JSON 数组 / Netscape 文本）注入 camofox 会话。"""
    global _cookies_imported
    if _cookies_imported or not raw.strip():
        return 0
    _cookies_imported = True
    key = _camofox_key()
    if not key:
        _LOG.warning("camofox: 配置了 cookie 但没拿到 CAMOFOX_API_KEY，跳过注入")
        return 0

    items: list[dict] = []
    text = raw.strip()
    if text.startswith("["):
        try:
            for node in json.loads(text):
                if isinstance(node, dict) and node.get("name") and "value" in node:
                    items.append({
                        "name": node["name"],
                        "value": str(node["value"]),
                        "domain": node.get("domain") or host,
                        "path": node.get("path") or "/",
                    })
        except ValueError:
            _LOG.warning("camofox: cookie JSON 解析失败，按请求头格式处理")
    if not items:
        for chunk in text.split(";"):
            name, _, value = chunk.strip().partition("=")
            if name and value:
                items.append({"name": name, "value": value, "domain": host, "path": "/"})
    if not items:
        return 0
    try:
        data = _api(
            "POST",
            f"/sessions/{urllib.parse.quote_plus(_USER)}/cookies",
            {"cookies": items[:500]},
            auth=True,
            timeout=60,
        )
        count = int(data.get("count") or 0)
        _LOG.info("camofox: 已注入 %s 条登录 cookie（%s）", count, host)
        return count
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("camofox: 注入 cookie 失败（不影响公开页）: %s", exc)
        return 0


def _log_diag(diag: list[str], line: str, log_path=None) -> None:
    diag.append(line)
    if not log_path:
        return
    try:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {line}\n")
    except OSError:
        pass


def _open_tab(url: str, diag: list[str], log_path=None) -> str:
    """建标签（含一次重试：首次导航偶发 30s 超时，站点慢时很常见）。"""
    last: Exception | None = None
    for attempt in range(1, 3):
        try:
            data = _api(
                "POST",
                "/tabs",
                {"userId": _USER, "sessionKey": _USER, "url": url},
                timeout=180,
            )
            tab_id = data.get("tabId")
            if tab_id:
                _log_diag(diag, f"tab={tab_id} http={data.get('httpStatus')} nav={data.get('navigationOk')}", log_path)
                return tab_id
            last = RuntimeError(f"camofox 未返回 tabId: {data}")
        except Exception as exc:  # noqa: BLE001
            last = exc
            _log_diag(diag, f"建标签失败（第 {attempt} 次）: {type(exc).__name__}: {exc}", log_path)
    raise RuntimeError(f"camofox 建标签失败: {last}")


_PROBE = (
    "JSON.stringify({t:document.title,href:location.href,"
    "len:document.documentElement.outerHTML.length,"
    "rs:document.readyState,"
    "body:(document.body?document.body.innerText.slice(0,120):'')})"
)


def _poll_until_ready(tab_id: str, url: str, budget: float, diag: list[str], log_path=None) -> tuple[str, str]:
    """轮询直到不再是被挑战页；返回 (html, 最终 URL)。

    与原实现同款策略：预算过半时刷新一次（首次请求有时只发 tk 不跳转）。
    """
    start = time.time()
    reloaded = False
    html = ""
    final_url = url
    while time.time() - start < budget:
        elapsed = time.time() - start
        if not reloaded and elapsed > budget * 0.55:
            reloaded = True
            try:
                _api("POST", f"/tabs/{tab_id}/refresh", {"userId": _USER}, timeout=90)
                _log_diag(diag, "挑战未过 → 刷新一次", log_path)
            except Exception as exc:  # noqa: BLE001
                _log_diag(diag, f"刷新失败: {type(exc).__name__}: {exc}", log_path)
        time.sleep(1.5)
        try:
            info = json.loads(_evaluate(tab_id, _PROBE) or "{}")
        except Exception as exc:  # noqa: BLE001  导航中执行上下文会短暂失效
            _log_diag(diag, f"探测失败（继续等）: {type(exc).__name__}: {exc}", log_path)
            continue
        final_url = info.get("href") or final_url
        title = (info.get("t") or "").strip()
        length = int(info.get("len") or 0)
        if title:
            _log_diag(diag, f"[{elapsed:4.1f}s] title={title[:40]!r} len={length}", log_path)
        if length >= _MIN_REAL_HTML and not any(m in title.lower() for m in _BLOCK_MARKERS):
            try:
                html = _evaluate(tab_id, "document.documentElement.outerHTML", timeout=120) or ""
            except Exception as exc:  # noqa: BLE001
                _log_diag(diag, f"取 DOM 失败: {type(exc).__name__}: {exc}", log_path)
                continue
            if html and not looks_blocked(html):
                return html, final_url
        if length >= _MIN_REAL_HTML:
            # 标题还是盾页但内容已经很大：把 HTML 拿出来交给 looks_blocked 判
            try:
                html = _evaluate(tab_id, "document.documentElement.outerHTML", timeout=120) or ""
            except Exception:  # noqa: BLE001
                continue
            if html and not looks_blocked(html):
                return html, final_url
    return html, final_url


def _collect(tab_id: str, url: str, diag: list[str], log_path=None) -> tuple[list[dict], str | None]:
    """取 cookie（storage_state 优先，退化为 document.cookie）与 UA。"""
    host = urllib.parse.urlsplit(url).hostname or ""
    cookies: list[dict] = []
    if _camofox_key():
        try:
            state = _api(
                "GET",
                f"/sessions/{urllib.parse.quote_plus(_USER)}/storage_state",
                auth=True,
                timeout=60,
            )
            cookies = _cookies_from_state(state, host)
            _log_diag(diag, f"storage_state cookie={[c['name'] for c in cookies]}", log_path)
        except Exception as exc:  # noqa: BLE001
            _log_diag(diag, f"storage_state 导出失败: {type(exc).__name__}: {exc}", log_path)
    if not cookies:
        try:
            raw = _evaluate(tab_id, "document.cookie", timeout=30) or ""
            for chunk in str(raw).split(";"):
                name, _, value = chunk.strip().partition("=")
                if name:
                    cookies.append({"name": name, "value": value, "domain": host, "path": "/"})
            if cookies:
                _log_diag(diag, f"document.cookie 回退 cookie={[c['name'] for c in cookies]}", log_path)
        except Exception as exc:  # noqa: BLE001
            _log_diag(diag, f"读 document.cookie 失败: {type(exc).__name__}: {exc}", log_path)
    ua = None
    try:
        ua = _evaluate(tab_id, "navigator.userAgent", timeout=30)
    except Exception:  # noqa: BLE001
        pass
    return cookies, ua


# ---------------------------------------------------------------- 对外：过盾取 cookie


def solver_request_get(
    solver_url: str,
    url: str,
    session: str = "",
    max_timeout_s: float = 60.0,
    diag: list[str] | None = None,
) -> dict | None:
    """FlareSolverr 兼容 ``request.get``：渲染 ``url`` 并过 CF。

    返回 ``{"html", "cookies", "cookie_header", "user_agent"}``；任何失败返回
    ``None``，由调用方落到 camofox 兜底。⚠ TRAWL v1.12 的 session 会
    Scrape deadline exceeded，请保持 ``session`` 留空（无会话模式）。
    """
    diag = diag if diag is not None else []
    base = (solver_url or "").strip().rstrip("/")
    if not base:
        return None
    payload: dict = {"cmd": "request.get", "url": url,
                     "maxTimeout": int(max(5000, float(max_timeout_s) * 1000))}
    if (session or "").strip():
        payload["session"] = session.strip()
    request = urllib.request.Request(
        base + "/v1",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=max(30.0, float(max_timeout_s) + 30.0)) as response:
            data = json.loads(response.read().decode("utf-8", "replace") or "{}")
    except Exception as exc:  # noqa: BLE001
        _log_diag(diag, f"solver 请求失败: {type(exc).__name__}: {exc}")
        return None
    if data.get("status") != "ok":
        _log_diag(diag, f"solver 应答非 ok: {data.get('status')} {str(data.get('message'))[:70]}")
        return None
    solution = data.get("solution")
    if not isinstance(solution, dict):
        _log_diag(diag, "solver 应答缺 solution")
        return None
    items = solution.get("cookies")
    cookies = [c for c in (items or []) if isinstance(c, dict) and c.get("name")]
    return {
        "html": solution.get("response") or "",
        "cookies": cookies,
        "cookie_header": "; ".join(f"{c['name']}={c['value']}" for c in cookies),
        "user_agent": solution.get("userAgent"),
    }


def browser_fetch(
    url: str,
    *,
    profile_dir=None,
    browser_path: str | None = None,
    headless: bool = True,
    proxy: str | None = None,
    challenge_timeout: float = 45.0,
    stealth: bool = True,
    minimize: bool = False,
    log_path=None,
    render_backend: str = "solver",
    solver_url: str = "",
    solver_session: str = "",
) -> dict:
    """渲染 ``url`` 并过 Cloudflare，取 DOM / cookie / UA。

    ``render_backend="solver"``（默认）：先经 FlareSolverr 兼容服务
    （``solver_url``）全渲染，失败/被拦自动落到 camofox 兜底；
    ``"camofox"``：只用 camofox（原行为）。

    返回 ``{"html", "cookies", "cookie_header", "user_agent", "url", "blocked", "raw_html", "diag"}``。
    一直停在挑战页时 ``html=None``、``blocked=True``、``cookies=[]``。
    """
    diag: list[str] = []

    # ---------- 渲染后端 1：solver（优先） ----------
    backend = (render_backend or "solver").strip().lower()
    if backend == "solver":
        if not (solver_url or "").strip():
            _log_diag(diag, "render_backend=solver 但未配置 solver_url → 直接走 camofox", log_path)
        else:
            _log_diag(diag, f"渲染后端 solver: {solver_url.strip()} session={solver_session or '-'}", log_path)
            result = solver_request_get(solver_url, url, solver_session,
                                        float(challenge_timeout or 45.0) + 15.0, diag)
            html = (result or {}).get("html") or ""
            if html and not _is_challenge(html):
                cookies = (result or {}).get("cookies") or []
                _log_diag(diag, f"solver 成功: html_len={len(html)} cookies={len(cookies)}", log_path)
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
            _log_diag(diag, "solver 未拿到有效页面 → 落到 camofox 兜底", log_path)
    else:
        _log_diag(diag, f"渲染后端 camofox（render_backend={backend}）", log_path)

    # ---------- 渲染后端 2：camofox（camofox 模式的主路径 / solver 模式的兜底） ----------
    _log_diag(diag, f"camofox={_camofox_url()} user={_USER} budget={challenge_timeout}s", log_path)
    if proxy:
        _log_diag(diag, f"忽略 proxy={proxy}（camofox 整机代理由容器环境变量控制）", log_path)
    budget = max(10.0, float(challenge_timeout or 45.0))
    tab_id = _open_tab(url, diag, log_path)
    try:
        html, final_url = _poll_until_ready(tab_id, url, budget, diag, log_path)
        blocked = looks_blocked(html)
        cookies, ua = _collect(tab_id, final_url or url, diag, log_path)
        if blocked:
            _log_diag(diag, f"挑战未过（html_len={len(html or '')}）→ 丢弃无效 cookie", log_path)
            cookies = []
        header = _cookie_header(cookies)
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
    finally:
        _close_tab(tab_id)


# ---------------------------------------------------------------- 对外：登录态抓取

# 登录态探测：读 Inertia 的 data-page JSON（与原实现同一个口径）
_AUTH_PROBE = (
    "(() => { const el=document.querySelector('script[data-page=\"app\"]');"
    " const hasPage=!!el;"
    " if(!el) return JSON.stringify({ok:false,hasPage:false,loggedIn:null,status:null});"
    " try{const d=JSON.parse(el.textContent);"
    "   const props=(d&&d.props)||null;"
    "   const auth=(props&&props.auth)||null;"
    "   const loggedIn=!!(auth&&auth.user);"
    "   const status=(props&&props.status!=null)?props.status:null;"
    "   const a=(props&&props.article)||null;"
    "   const has=!!a;"
    "   const ok=has&&!!(a.title||a.video_id);"
    "   return JSON.stringify({ok:ok,authed:has,loggedIn:loggedIn,hasPage:hasPage,status:status});"
    " }catch(e){ return JSON.stringify({ok:false,authed:false,loggedIn:null,"
    "   hasPage:hasPage,status:null,err:String(e)});}"
    " })()"
)


def browser_auth_fetch(
    url: str,
    *,
    profile_dir=None,
    browser_path: str | None = None,
    headless: bool = False,
    proxy: str | None = None,
    login_timeout: float = 180.0,
    log_path=None,
    diag=None,
    cookies: str = "",
    user_agent: str = "",
) -> dict:
    """经 camofox 打开 ``url``，等登录态就绪后取 DOM / cookie / UA。

    与原实现的差别：camofox 是无人值守的，**没有「弹窗让人手动登录」这条路**。
    登录态靠两条路进 camofox 会话：
      ① ``cookies`` 参数（插件配置里粘贴的 Cookie 请求头 / JSON / Netscape）；
      ② camofox 会话本身的持久化 profile（之前注入过就一直有效）。

    返回 ``{"html", "ok", "cookies", "cookie_header", "user_agent", "url",
    "raw_html", "diag", "decided_absent"}``，语义与原实现一致。
    """
    diag = diag if diag is not None else []
    host = urllib.parse.urlsplit(url).hostname or ""
    _log_diag(diag, f"camofox={_camofox_url()} user={_USER} budget={login_timeout}s", log_path)
    if cookies:
        _log_diag(diag, f"注入配置 cookie → camofox 会话（{host}）", log_path)
        _import_cookies(cookies, host)

    tab_id = _open_tab(url, diag, log_path)
    deadline = time.time() + max(10.0, float(login_timeout or 180.0))
    authed = False
    decided_absent = False
    last_html = ""
    last_logged = 0.0
    try:
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                parsed = json.loads(_evaluate(tab_id, _AUTH_PROBE) or "{}")
            except Exception as exc:  # noqa: BLE001
                _log_diag(diag, f"探测失败（继续等）: {type(exc).__name__}", log_path)
                continue
            if parsed.get("authed"):
                authed = True
                break
            if parsed.get("status") == 404:
                _log_diag(diag, "Inertia status=404 → 条目不存在", log_path)
                decided_absent = True
                break
            if parsed.get("loggedIn") is True:
                _log_diag(diag, "登录态正常但无 article → 条目不存在", log_path)
                decided_absent = True
                break
            now = time.time()
            if now - last_logged > 3.0:
                last_logged = now
                state = "未登录" if parsed.get("loggedIn") is False else "登录态未知"
                _log_diag(diag, f"等待登录态（{state}）；camofox 无人值守，需粘贴 cookie 或先注入会话", log_path)
        try:
            last_html = _evaluate(tab_id, "document.documentElement.outerHTML", timeout=120) or ""
        except Exception as exc:  # noqa: BLE001
            _log_diag(diag, f"取 DOM 失败: {type(exc).__name__}: {exc}", log_path)
        cookies_out, ua = _collect(tab_id, url, diag, log_path)
        if ua is None and user_agent:
            ua = user_agent
        if not authed and not decided_absent:
            _log_diag(diag, f"login_timeout 内未完成登录（url={url}）", log_path)

        # 与原实现一致：html 有货且能解析出 article 才算 ok
        article_ok = bool(last_html) and bool(
            re.search(r'"article"\s*:\s*\{', last_html) or '"video_id"' in last_html
        )
        ok = authed and article_ok
        return {
            "html": last_html if ok else None,
            "ok": ok,
            "cookies": cookies_out,
            "cookie_header": _cookie_header(cookies_out),
            "user_agent": ua,
            "url": url,
            "raw_html": last_html,
            "diag": diag,
            "decided_absent": decided_absent,
        }
    finally:
        _close_tab(tab_id)
