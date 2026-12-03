"""supjav.com 影片元数据插件（amane）。

supjav.com 是 JAV（有码 / 无码 / 中文字幕 / FC2 素人）在线片库。本站
**无法从番号直连**——文章页是 ``https://supjav.com/{站点自增 id}.html``
（例：``/302946.html``），id 与番号（HMN-625 之类）无关，只能先搜索再进详情页。
这是「站内搜索 + 详情解析」两跳结构的典型代表。

站点结构（2026-09-27 用本机浏览器过 Cloudflare 后**实测**，非推断）
------------------------------------------------------------------

**① Cloudflare Managed Challenge 是最大的门槛。**
curl_cffi 无论怎么模拟指纹（chrome/safari/firefox 全试过）都只能拿到
``cType: 'managed'`` 的挑战页；无头 Chrome（``--headless=new``，即使换了 UA、
注入反自动化脚本）也过不去。**只有有头 Chrome 能自动过关**。
所以插件内置了一个极简 CDP 客户端：真起一个有头 Chrome（窗口立刻最小化）
跑一遍挑战 → 导出 ``cf_clearance`` + UA → **关掉浏览器**，之后所有请求都走
宿主的 curl_cffi（带这串 cookie）——快、省、且能吃到宿主的限速与代理。
``cf_clearance`` 绑定客户端 IP + UA，所以 cookie 与 UA 必须成对使用。

**② 列表页（站内搜索 ``/?s=<番号>``，WordPress 风格）**::

    <div class="posts clearfix">
      <div class="post">
        <a href="https://supjav.com/302946.html" class="img" title="…">
          <img data-original="https://img.supjav.com/images/2024/10/hmn625pl.jpg!320x216.jpg" class="thumb">
        </a>
        <div class="con">
          <h3 itemprop="name headline"><a href="https://supjav.com/302946.html">标题</a></h3>
          <div class="meta">2024/10/23<span class="date">81832 Views</span></div>
        </div>
      </div>
    </div>

* 封面带 CDN 尺寸后缀 ``!320x216.jpg``，取 ``!`` 前才是原图。
* **发布日期只出现在列表页**（``div.con div.meta`` 的第一个文本节点），
  详情页里根本没有日期 —— 所以日期靠候选条目带过来。
* 同一部作品常有多条（``[Reducing Mosaic]`` / ``[4K]`` / ``[Chinese Subtitles]``
  等前缀版本），插件按 ``article_preference`` 打分挑一条。

**③ 详情页**::

    <div class="video-wrap"><div class="left">
      <div class="archive-title"><h1>标题</h1></div>
      <div id="player-wrap" class="player-wrap" style="background-image: url(https://img.supjav.com/images/2024/10/hmn625pl.jpg);">
    </div></div>
    <div class="content content-padding"><div class="post-meta clearfix">
      <img src="https://img.supjav.com/images/2024/10/hmn625pl.jpg" class="img">
      <h2>标题</h2>
      <div class="cats">
        <p class="cat"><a href="/category/reducing-mosaic">Reducing Mosaic</a></p>
        <p><span>Maker : </span><a href="/category/maker/honnaka">Honnaka</a></p>
        <p><span>Cast : </span><a href="/category/cast/kasui-jun">Kasui Jun</a></p>
      </div>
      <div class="tags"><a href="/tag/creampie" rel="tag">Creampie</a>…</div>
    </div></div>

* 标题：``div.video-wrap h1``（全页只有 1 个 h1，``You May Also Like`` 用的是 h2）。
* 封面：``div#player-wrap`` 的 ``style`` 里的 ``url(...)``，或 ``div.post-meta img``；
  **详情页封面是原图**（无 ``!`` 后缀），所以优先用它。
* 女优 / 片商 / 标签都走 URL 路径匹配：``/category/cast/``、``/category/maker/``、``/tag/``。
* **详情页没有日期、没有时长、没有剧照**（``post-content`` 是空的），
  ``og:`` 标签、JSON-LD 也都没有。
* FC2 作品标题形如 ``FC2PPV 4551862 …``（无 dash），女优栏整块缺失。

**④ 语言目录**：``/zh/`` 有中文标题、``/ja/`` 日文，结构与英文版一致，
文章地址形如 ``/zh/301856.html``。``lang_path`` 默认留空（英文版）。

**⑤ FC2 番号的搜索写法很关键**（实测）::

    ?s=FC2-PPV-4981113   → 0 条   ← 宿主给的规范写法，本站搜不到！
    ?s=FC2PPV-4981113    → 0 条
    ?s=FC2PPV 4981113    → 1 条 ✓
    ?s=4981113           → 1 条 ✓

  所以番号形如 ``FC2-PPV-xxxxxxx`` 时改用「``FC2PPV <纯数字>`` → ``<纯数字>``」
  两跳搜索（``_search_variants`` 里做掉）。

设计取舍
--------

* **两跳**：先 ``?s=<番号>`` 搜出候选，再进详情页。搜索结果里已经有「标题 + 封面 + 日期」，
  所以即使详情页抓不到，也能降级返回最小元数据（``accept_search_result`` 控制）。
* **选择器全部可配**：mapping 到 settings 面板，改类目不用改代码。
* **命中与否都要有诊断**：``debug/debug.log`` 记每一步，并打印**每个选择器的命中数**
  （``h1=1, div#player-wrap::attr(style)=1``）。一行 ``=0`` 就是「站点换皮了」最快的信号。
* 遇到验证码/Cloudflare 拦截页时**不静默返回 None**，而是抛带原因的 ``SourceError``。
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
from urllib.parse import quote, urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, Field


# ---------- 请求头 ----------
#
# 站点的 Cloudflare 除了查 cookie，也看这套导航头。带全它更像浏览器，
# 少很多无谓的挑战；UA 必须与拿到 cf_clearance 时的那个一致（见 _headers）。
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_BROWSER_HEADERS: dict[str, str] = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
              "image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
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
# ``issubclass()`` 为假，宿主报 "plugin.py must define a FilmSourcePlugin ... subclass
# named Plugin"——即便插件代码完全正确。
#
# 解法和 javarchive / fc2cmadb 插件一致：按优先级走 ``importlib.import_module``，
# 优先命中宿主自己在用的模块（``importlib`` 会走 ``sys.modules``）。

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

BASE = "https://supjav.com"
# 封面图片自己的域名（宿主用它建限速器；ResourceStore 下载封面会打到这儿）
IMAGE_HOST = "https://img.supjav.com"


# ---------- 配置 ----------
#
# 所有旋钮都是标量（str/int/bool/float），宿主配置面板才能直接编辑。
# 中文标题写在 Field(title=..., description=...) 里：amane 的插件设置表单由
# JSON Schema 渲染，插件专属字段没有内置 i18n 词条，标签取 ``schema.title``、
# 说明取 ``schema.description``（三级回退的最后一级）。**字段名保持英文**，
# 因为宿主的敏感字段脱敏是按名字匹配 ``token`` / ``api_key`` / ``secret`` 的。


class SupjavConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # --- 基础 ---
    base_url: str = Field(
        default=BASE,
        title="站点基址",
        description="正常不用改，站长换域名时才需要。结尾不要带斜杠。已知镜像：supjav.com。",
    )
    lang_path: str = Field(
        default="",
        title="语言目录",
        description="站点语言前缀：英文版留空；填 zh 走 https://supjav.com/zh/...，"
        "填 ja 走日文版。标题语言随之变化，番号不受影响。",
    )
    search_path: str = Field(
        default="/?s={q}",
        title="站内搜索路径",
        description="本站是 WordPress 风格搜索。{q} 会替换成番号。如果你的域名变了导致搜索失效，"
        "在这里改成实际路径，例如 /search?q={q}。",
    )
    article_url_template: str = Field(
        default="{base}/{id}.html",
        title="详情页模板",
        description="文章页地址模板，{base} 是站点基址，{lang} 是语言目录，{id} 是搜索得到的站内编号。",
    )

    # --- 发现 ---
    try_variants: bool = Field(
        default=True,
        title="尝试番号变体",
        description="站内搜索无果时，再试 SONE353 / SONE 353 等写法（多花一到三次请求）。"
        "FC2 番号的「FC2PPV 纯数字 / 纯数字」两跳搜索是必须的，不受本开关影响。",
    )
    fallback_engines: str = Field(
        default="",
        title="备用搜索引擎",
        description="站内搜索全灭时的兜底，逗号分隔的 URL 模板，{q} 替换成番号。"
        "留空表示只用站内搜索。可填第三方 SearXNG 实例等，"
        "注意多数公共引擎会对机房 IP 弹验证码。",
    )
    verify_number: bool = Field(
        default=True,
        title="校验详情页番号",
        description="详情页正文里必须出现该番号才认这条结果，避免搜到同名但不同番号的作品。"
        "站点标题写法特殊导致误判时可以关掉。",
    )
    accept_search_result: bool = Field(
        default=True,
        title="搜索结果可直接用",
        description="详情页抓不动时，退化成用搜索结果里的「标题 + 封面」返回最小元数据。"
        "宁缺毋滥可以关。",
    )
    list_thumb_fallback: bool = Field(
        default=True,
        title="用列表封面兜底",
        description="详情页拿不到封面时，用搜索结果列表里的封面图（data-original）顶上。",
    )
    article_preference: str = Field(
        default="4k, chinese, chn sub, subtitle, uncensored, reducing",
        title="同号多版本偏好",
        description="同一部作品本站常有多条（[4K]、[Chinese Subtitles]、[Reducing Mosaic]…）。"
        "无前缀的版本永远优先；都有前缀时按这里的顺序挑，逗号分隔、越靠前越优先。",
    )

    # --- 解析选择器（都可改，日志会打印每个选择器的命中数）---
    # 下面这些默认值 = 2026-09-27 实测的真实结构，不是猜的。
    title_selector: str = Field(
        default="div.video-wrap h1::text, div.archive-title h1::text, "
        "div.post-meta h2::text, h1::text",
        title="标题选择器",
        description="逗号分隔、按顺序尝试。详情页全页只有 1 个 h1（You May Also Like 用 h2）。",
    )
    cover_selector: str = Field(
        default="div#player-wrap::attr(style), div.post-meta img::attr(src), "
        "div#player-wrap img::attr(src), meta[property='og:image']::attr(content)",
        title="封面选择器",
        description="详情页封面写在播放器的 background-image 里（插件会自动从 url(...) 里抠出来），"
        "另一份在 post-meta 的 img 上。两处都是**原图**，不带 ! 尺寸后缀。",
    )
    release_selector: str = Field(
        default="",
        title="发布日期选择器",
        description="**留空即可**：本站详情页压根没有发布日期，日期来自搜索列表条目。"
        "只有你发现了新位置才需要填。",
    )
    maker_selector: str = Field(
        default="div.cats a[href*='/maker/']::text, div.cats a[href*='/studio/']::text",
        title="片商选择器",
        description="按 URL 路径包含匹配而不是 class 名：换皮时路径最不容易变。"
        "取不到会再从正文的「Maker : xxx」里正则兜底。",
    )
    cast_selector: str = Field(
        default="div.cats a[href*='/cast/']::text, div.cats a[href*='/actress/']::text",
        title="女优选择器",
        description="同上，按 URL 路径匹配。FC2 作品页面整块没有 Cast，属正常。",
    )
    tags_selector: str = Field(
        default="div.tags a[href*='/tag/']::text, div.cats a[href*='/tag/']::text",
        title="标签选择器",
        description="按 URL 路径匹配标签链接。",
    )
    category_selector: str = Field(
        default="div.cats p.cat a::text",
        title="分类选择器",
        description="有码 / 无码 / 中文字幕这类大类。默认只用于日志（不写进元数据），"
        "需要时可以自己接。",
    )
    extras_selector: str = Field(
        default="",
        title="剧照选择器",
        description="剧照容器（可选）。本站详情页**没有剧照墙**，默认留空不开。",
    )

    # --- 数据开关 ---
    include_actors: bool = Field(
        default=True,
        title="抓取女优",
        description="从详情页抓出演者列表。",
    )
    include_tags: bool = Field(
        default=True,
        title="抓取标签",
        description="从详情页抓标签列表。",
    )
    include_studio: bool = Field(
        default=True,
        title="抓取片商",
        description="从详情页抓 Maker（片商 / 发行商）。",
    )
    strip_title_prefix: bool = Field(
        default=True,
        title="去掉标题方括号前缀",
        description="本站标题几乎都带「[4K]」「[Reducing Mosaic]」「[Chinese Subtitles]」这类前缀，"
        "默认剥掉开头所有 [xxx] 片段（只影响标题，不影响番号匹配）。",
    )
    tags_max: int = Field(
        default=24,
        title="标签上限",
        description="最多保留多少个标签。",
    )
    tags_drop: str = Field(
        default="supjav,hd,video,jav",
        title="剔除的标签",
        description="要剔除的标签，逗号分隔（大小写不敏感）。留空表示不剔除。",
    )
    cover_allow_gif: bool = Field(
        default=True,
        title="允许 GIF 封面",
        description="允许 GIF 当封面。多数 JAV 站封面是 JPG，装饰性 GIF 已被 logo/banner 等黑名单拦掉。",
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
        description="把搜索页 / 详情页落盘到 debug 目录（按番号命名，重复运行覆盖）。"
        "调优选择器时请把这个目录发给开发者。",
    )
    cache_resolved: bool = Field(
        default=True,
        title="缓存番号→地址",
        description="命中一次后写入 resolved.json，下次跳过搜索，直接进详情页。",
    )
    index_file: bool = Field(
        default=True,
        title="读取手工索引",
        description="支持自己写 debug/index.csv（每行「番号,详情页 URL」），给已知 URL 用。",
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
# 注意：**别把 "challenge-platform" 当特征**！挑战页里有它，但真页面也会被
# Cloudflare 塞一段 /cdn-cgi/challenge-platform/scripts/jsd/main.js（JSD 检测脚本），
# 拿它当判据会把正常页面误判成拦截页。用下面这些只在挑战页出现的。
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


def _local_blob(node, own: str, extra: str = "") -> str:
    """取「这一个条目自己的文字」，用于番号比对。

    **不能用祖先的全部文本**：搜索页顶部的 ``Search Result For: HMN-625(0)``
    就在祖先里，一旦把它算进来，任何一条无关结果都会「命中」番号。
    所以只收「看起来像条目容器」的祖先（内部指向详情页的链接 ≤ 2 个、
    文字长度 < 300），整页容器会被这两条挡掉。
    """
    parts = [own, extra]
    try:
        ancestors = node.xpath("ancestor::*[position()<=2]")
    except Exception:  # noqa: BLE001
        ancestors = []
    for ancestor in ancestors:
        try:
            # <html> / <body> 的文本 = 整页文本，永远不能算进来（页头的
            # "Search Result For: HMN-625(0)" 就在那儿）
            if getattr(ancestor.root, "tag", None) in ("html", "body"):
                continue
            if len(ancestor.css("a[href*='.html']")) > 2:
                continue
            text = _squash(" ".join(_safe_css(ancestor, "::text")))
        except Exception:  # noqa: BLE001
            continue
        if text and len(text) < 300:
            parts.append(text)
    return " ".join(part for part in parts if part)


_ARTICLE_HREF_RE = re.compile(r"(\d{3,9})\.html")


def _strip_cdn_suffix(url: str) -> str:
    """列表封面常带 CDN 参数，形式 ``xxx.jpg!thumb`` —— 取 ``!`` 前的原图。

    第三方工具 supjavd 也是这么干的（``thumb.split("!")[0]``）。
    """
    head, sep, _tail = (url or "").partition("!")
    return head if sep else url


def _abs_url(url: str, base: str) -> str:
    """补齐相对 / 协议相对地址。"""
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return urljoin(base, url)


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

    ``h1 a::text`` 这种写法存在时原样使用；否则退化成 ``::text``、
    ``后代文本``、``::attr(title)`` 三种写法——<h1><a>标题</a></h1>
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


def _all_texts(sel, selector: str) -> list[str]:
    out: list[str] = []
    for part in _split_selectors(selector):
        for expr in _text_exprs(part):
            for value in _safe_css(sel, expr):
                value = _squash((value or "").strip())
                if value and value not in out:
                    out.append(value)
    return out


_COVER_ATTRS = ("data-original", "data-original-src", "data-src", "src", "content", "poster")

_STYLE_URL_RE = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", re.I)


def _extract_style_url(value: str) -> str:
    """``background-image: url(https://x/y.jpg);`` → ``https://x/y.jpg``。

    本站详情页的封面就写在播放器的 ``style`` 里，所以取 ``::attr(style)``
    之后必须再过一道这个。
    """
    text = (value or "").strip()
    if "url(" not in text.lower():
        return text
    match = _STYLE_URL_RE.search(text)
    return match.group(1).strip() if match else ""


def _first_image_source(sel, selector: str, allow_gif: bool = True) -> str | None:
    """逐个选择器、逐个候选属性找第一张合格图片。

    每部分若自带 ``::attr(x)`` 就按它来；否则按
    ``data-original → data-src → src → content → poster`` 顺序试
    （列表页懒加载普遍用 ``data-original``）。
    """
    for part in _split_selectors(selector):
        if _has_pseudo(part):
            for value in _safe_css(sel, part):
                value = _strip_cdn_suffix(_extract_style_url(value))
                if value and not _is_bad_image(value, allow_gif):
                    return value
            continue
        base = _bare(part)
        for attr in _COVER_ATTRS:
            for value in _safe_css(sel, f"{base}::attr({attr})"):
                value = _strip_cdn_suffix(_extract_style_url(value))
                if value and not _is_bad_image(value, allow_gif):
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


# ---------- 番号与号码匹配 ----------

# 番号前缀里也可能带数字（FC2 / 1PONDO / 300MIUM / 259LUXU…），所以 charset
# 要含数字；但「纯数字」不是番号，靠 _code_parts 里的字母检查挡掉。
_CODE_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9&\-]*?)[-_\s]*(\d{2,8})$")

# FC2 系列番号：FC2-PPV-4981113 / FC2PPV 4981113 / FC2 4981113 / 纯数字
_FC2_RE = re.compile(r"^FC2(?:[-_\s]?PPV)?[-_\s]*(\d{4,9})$", re.I)


def _code_parts(number: str) -> tuple[str, str] | None:
    """``SONE-353`` → ``("SONE", "353")``；纯数字（不是番号）返回 None。"""
    m = _CODE_RE.match((number or "").strip())
    if not m:
        return None
    prefix = m.group(1).strip("-&").upper()
    digits = m.group(2)
    if not any(ch.isalpha() for ch in prefix):
        return None
    return (prefix, digits) if prefix and digits else None


def _fc2_digits(number: str) -> str | None:
    """``FC2-PPV-4981113`` / ``FC2PPV 4981113`` / ``FC2 4981113`` → ``"4981113"``。"""
    m = _FC2_RE.match((number or "").strip())
    return m.group(1) if m else None


def _code_pattern(number: str) -> re.Pattern[str] | None:
    """构造在自由文本里识别该番号的正则。

    要求能容忍 ``SONE-353`` / ``SONE353`` / ``SONE 353`` / ``SONE-0353``
    这些写法，但不能把 ``SONE-3537`` 认成 ``SONE-353``（尾部有数字环视守卫）。

    **FC2 特例（2026-09-27 实测修）**：amane 在 FC2 路由里给的规范写法是
    ``FC2-3125926``，而本站标题一律写成 ``FC2PPV 3125926``。旧版按
    ``FC2[-_\\s]*3125926`` 生成，中间的 ``PPV`` 不匹配，于是**明明搜到了条目
    却被判成错配**（日志里表现为「命中 0 条」）。FC2 的身份信息全在那串数字上，
    ``FC2`` / ``PPV`` 只是前后缀，所以这里把它们做成**可选**：

        ``FC2PPV 3125926`` / ``FC2-PPV-3125926`` / ``FC2 3125926`` /
        ``FC23125926`` / 光秃秃的 ``3125926``  全部算命中
    """
    digits = _fc2_digits(number)
    if digits:
        pattern = (
            r"(?<![0-9A-Za-z])"
            r"(?:FC2[-_\s]*(?:PPV[-_\s]*)?)?"  # FC2 / PPV 前缀可有可无
            r"0*"
            + digits
            + r"(?![0-9])"
        )
        try:
            return re.compile(pattern, re.I)
        except re.error:  # pragma: no cover
            return None

    parts = _code_parts(number)
    if not parts:
        return None
    prefix, digits = parts
    pattern = (
        r"(?<![0-9A-Za-z])"
        + re.escape(prefix).replace(r"\-", r"[-_\s]?")
        + r"[-_\s]*0*"
        + digits
        + r"(?![0-9])"
    )
    try:
        return re.compile(pattern, re.I)
    except re.error:  # pragma: no cover - 番号含奇怪字符
        return None


def _norm_code(number: str) -> str:
    """归一成「只留字母数字的小写串」，用于宽松比对。"""
    return re.sub(r"[^0-9a-z]", "", (number or "").lower())


def _variants(number: str) -> list[str]:
    """站内搜索可以尝试的番号写法（去重保序）。"""
    raw = (number or "").strip()
    parts = _code_parts(raw)
    out: list[str] = [raw]
    if parts:
        prefix, digits = parts
        for candidate in (f"{prefix}-{digits}", f"{prefix}{digits}", f"{prefix} {digits}"):
            if candidate not in out:
                out.append(candidate)
    return out


def _search_variants(number: str, enabled: bool) -> list[str]:
    """真正拿去 ``?s=`` 的查询串序列。

    FC2 特例（实测）：本站标题写 ``FC2PPV 4981113``，用宿主的规范写法
    ``FC2-PPV-4981113`` 搜**一条都搜不到**（0 条），必须换成
    ``FC2PPV 4981113`` 或干脆只搜纯数字。这两条是硬需求，不受 ``try_variants``
    开关影响，否则 FC2 路由永远空手而归。
    """
    raw = (number or "").strip()
    digits = _fc2_digits(raw)
    if digits:
        out = [f"FC2PPV {digits}", digits]
        if enabled:
            out.extend([f"FC2 {digits}", f"FC2PPV-{digits}"])
        return [q for i, q in enumerate(out) if q not in out[:i]]
    return _variants(raw) if enabled else [raw]


_ARTICLE_PREFIX_RE = re.compile(r"^\s*\[([^\]]{1,48})\]")


def _article_score(title: str, preference: str) -> int:
    """同一番号的多个版本里挑一条：无前缀最优先，其次按 ``preference`` 顺序。"""
    text = (title or "").strip()
    match = _ARTICLE_PREFIX_RE.match(text)
    if not match:
        return 1000
    tag = match.group(1).lower()
    for index, token in enumerate(
        t.strip().lower() for t in (preference or "").split(",") if t.strip()
    ):
        if token and token in tag:
            return 900 - index * 10
    return 100


# ---------- 日期 / 时长 ----------

_DATE_RE = re.compile(r"(\d{4})[-/\.](\d{1,2})[-/\.](\d{1,2})")


def _norm_date(raw: str) -> str | None:
    m = _DATE_RE.search(raw or "")
    if not m:
        return None
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


_TIME_LEN_RE = re.compile(
    r"(?:runtime|duration|length|収録時間|再生時間|时长|時間)\s*[:：]?\s*"
    r"(?:(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?|(\d{1,3})\s*(?:min|分|mins|minutes?))",
    re.I,
)


def _parse_runtime_minutes(text: str) -> int | None:
    """正文里的时长字符串 → 分钟。认 ``01:18:04`` / ``78:04`` / ``118 min`` / ``118分``。"""
    m = _TIME_LEN_RE.search(text or "")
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
    elif ":" in (m.group(0) or ""):  # MM:SS
        total = h * 60 + mi
        h = 0
    else:
        return None
    minutes = round(total / 60)
    return minutes if 0 < minutes < 1000 else None


_LABEL_KEYS = (
    r"Maker|Studio|Brand|Publisher|Production|Label"
    r"|Cast|Actress|Actor|Starring"
    r"|Tags?|Genre|Category|Keywords?"
    r"|Release[d]?|Releas|Pubdate|Date|投稿日|発売日|配信日"
    r"|Duration|Runtime|Length|収録時間|再生時間|時間|时长"
)

# 值用非贪婪 + 前瞻终止：文本里 ``Maker : X Cast : Y`` 是连着的
# （已 squash 成一行），没有前瞻会把 Cast 的值一起吞下来。
_LABEL_RE = re.compile(
    rf"(?<!\w)((?:{_LABEL_KEYS}))\s*[:：]\s*(.*?)(?=\s(?:{_LABEL_KEYS})\s*[:：]|$)",
    re.I,
)


def _label_map(text: str) -> dict[str, str]:
    """从可见文本里抓 ``Maker : xxx`` 这类键值对（CSS 选择器失效时的兜底）。"""
    out: dict[str, str] = {}
    for key, value in _LABEL_RE.findall(_squash(text) or ""):
        key = key.lower()
        value = _squash(value)
        if key and value and key not in out:
            out[key] = value
    return out


_SPLIT_RE = re.compile(r"[,，、/｜|]+")


def _split_names(raw: str) -> list[str]:
    return _unique(v.strip() for v in _SPLIT_RE.split(raw or "") if v.strip())


# ---------- 提供器 ----------


class SupjavProvider(FilmSourceProvider):
    """站内搜索 → 详情页 →（可选）正文正则兜底。"""

    def __init__(self, context: PluginContext, config: SupjavConfig) -> None:
        self._http = context.http_client
        self._web: WebClient = context.web_client
        self._config = config
        self._data_dir = Path(context.data_dir)
        self._debug_dir = self._data_dir / "debug"
        # Cloudflare 会话（cf_clearance + 拿它时用的 UA），内存 + 磁盘各存一份
        self._session: dict | None = None
        self._session_lock: asyncio.Lock | None = None
        self._plain_ua = _DEFAULT_UA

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
        self._log(f"=== 开始 {number} data_dir={self._data_dir}")

        # 1. 已知 URL：手工索引 / 命中缓存
        known = self._load_known()
        cached = known.get(number)
        if cached:
            url = cached.get("url") if isinstance(cached, dict) else str(cached)
            self._log(f"已知地址：{url}")
            hit = await self._fetch_detail(number, url, cached.get("thumb") if isinstance(cached, dict) else None)
            if hit is not None:
                return hit

        # 2. 站内搜索
        candidates, notes = await self._discover(number)
        if not candidates:
            # 3. 备用搜索引擎
            candidates, ext_notes = await self._external_search(number)
            notes.extend(ext_notes)
        if not candidates:
            return self._miss(number, notes or ["站内搜索没有返回任何候选链接"])

        # 同一部作品常有多条（[4K] / [Reducing Mosaic] / [Chinese Subtitles]…），
        # 先按偏好打分排序再依次尝试；sort 是稳定的，同分时保持列表页的
        # 原始顺序（站点就是按日期倒序排的，等于同分取最新）。
        candidates.sort(
            key=lambda c: -_article_score(c.get("title", ""), self._config.article_preference)
        )

        for cand in candidates[: self._max_candidates()]:
            self._log(
                f"候选 {cand['id']} title={cand.get('title', '')[:60]!r} "
                f"date={cand.get('date')} thumb={'有' if cand.get('thumb') else '无'}"
            )
            meta = await self._fetch_detail(
                number, cand["url"], cand.get("thumb"), cand.get("date")
            )
            if meta is not None:
                if self._config.cache_resolved:
                    self._remember(number, cand["url"], cand.get("thumb"))
                return meta

        notes.append(f"{len(candidates)} 个候选都不可用")
        # 详情页全挂但搜索有标题+封面 → 降级返回最小元数据
        if self._config.accept_search_result:
            fallback = self._from_search(number, candidates[0])
            if fallback is not None:
                self._log("详情页不可用，降级使用搜索结果的标题+封面")
                return fallback
        return self._miss(number, notes)

    def _max_candidates(self) -> int:
        return 3

    # ---------- 发现 ----------

    async def _discover(self, number: str) -> tuple[list[dict], list[str]]:
        """站内搜索，返回候选列表与诊断信息。"""
        from parsel import Selector

        candidates: list[dict] = []
        notes: list[str] = []
        pattern = _code_pattern(number)
        norm = _norm_code(number)
        base_host = urlsplit(self._config.base_url).netloc.lower()

        for query in _search_variants(number, self._config.try_variants):
            url = self._search_url(query)
            text, err = await self._get(url)
            if err:
                notes.append(f"站内搜索 {query!r} 失败：{err}")
                continue
            if self._config.debug_save_pages:
                self._dump(f"{_safe_name(number)}.search.html", text)
            if _is_challenge(text):
                notes.append(f"站内搜索 {query!r} 撞到人机验证/反爬页")
                continue
            sel = Selector(text=text)
            found = self._extract_candidates(sel, urlsplit(url).scheme + "://" +
                                             urlsplit(url).netloc, pattern, norm, number)
            self._log(f"站内搜索 {query!r}: 命中 {len(found)} 条"
                      f"（页内详情页链接共 {len(re.findall(_ARTICLE_HREF_RE, text))} 条）")
            for item in found:
                if all(item["id"] != existing["id"] for existing in candidates):
                    candidates.append(item)
            if candidates and not self._config.try_variants:
                break
            if candidates:
                break
        if not candidates:
            notes.append(f"站内搜索没找到番号 {number} 对得上的作品")
        self._log(
            f"发现阶段结束：候选 {len(candidates)} 条"
            + (f"（含 {len({c['host'] for c in candidates})} 个主机，目标主机 {base_host}）"
               if candidates else "")
        )
        return candidates, notes

    def _extract_candidates(
        self,
        sel,
        page_url: str,
        pattern: re.Pattern[str] | None,
        norm: str,
        number: str,
    ) -> list[dict]:
        """从搜索结果页挑出番号对得上的条目。

        2026-09-27 实测结构::

            div.posts > div.post
                a.img[href][title] > img.thumb[data-original]
                div.con > h3 > a[href][title]
                div.con > div.meta        → "2024/10/23<span>81832 Views</span>"

        但**不硬依赖这套 class**：先按这个结构取，取不到再退化成「扫所有指向
        本站详情页的 ``<a>``」，因为 ``/{id}.html`` 的 URL 形状比 class 稳得多。
        """
        target_host = urlsplit(self._config.base_url).netloc.lower()

        def keep(href: str) -> tuple[str, str] | None:
            """返回 (文章 id, 绝对 URL)，不合格则 None。"""
            match = re.search(r"(\d{3,9})\.html", href or "")
            if not match:
                return None
            full = href if href.startswith("http") else urljoin(page_url, href)
            host = urlsplit(full).netloc.lower()
            if host != target_host and not host.endswith("." + target_host):
                return None
            if re.search(r"/(category|tag|page|genre|cast|maker)/", urlsplit(full).path, re.I):
                return None
            return match.group(1), full

        def add(out: list[dict], seen: set[str], article_id: str, full: str, host: str,
                title: str, blob: str, thumb: str | None, date: str | None) -> None:
            if article_id in seen:
                return
            if pattern:
                # 严格：SONE-3534 这种相似番号不能混进来（尾部有数字环视守卫）
                ok = bool(pattern.search(blob))
            else:
                # 纯数字番号没有字母前缀，只能做子串宽松比对
                ok = bool(norm) and norm in _norm_code(blob)
            if not ok:
                return
            seen.add(article_id)
            out.append(
                {
                    "id": article_id,
                    "url": full,
                    "host": host,
                    "title": _squash(title)[:300],
                    "thumb": thumb,
                    "date": date,
                }
            )

        out: list[dict] = []
        seen: set[str] = set()

        # ① 首选：真实列表结构
        for post in sel.css("div.posts div.post, div.post"):
            anchor = post.css("div.con h3 a[href*='.html']") or post.css("a.img[href*='.html']")
            if not anchor:
                continue
            href = (anchor[0].attrib.get("href") or "").strip()
            parsed = keep(href)
            if not parsed:
                continue
            article_id, full = parsed
            title = _squash(
                post.css("div.con h3 a::text").get()
                or anchor[0].attrib.get("title")
                or _squash(" ".join(_safe_css(post, "div.con h3 ::text")))
            )
            thumb = None
            for attr in ("data-original", "data-src", "src"):
                for value in _safe_css(post, f"img::attr({attr})"):
                    value = _strip_cdn_suffix(_extract_style_url(value))
                    if value and not _is_bad_image(value):
                        thumb = _abs_url(value, page_url)
                        break
                if thumb:
                    break
            date = None
            for raw in _safe_css(post, "div.con div.meta::text") + _safe_css(post, "div.meta::text"):
                date = _norm_date(raw)
                if date:
                    break
            blob = " ".join(
                x for x in (
                    title,
                    anchor[0].attrib.get("title") or "",
                    " ".join(_safe_css(post, "img::attr(alt)")),
                    _squash(" ".join(_safe_css(post, "::text"))),
                ) if x
            )
            add(out, seen, article_id, full, urlsplit(full).netloc.lower(),
                title, blob, thumb, date)

        if out:
            return out

        # ② 兜底：结构变了也能找到「指向详情页的链接」
        for node in sel.css("a[href*='.html']"):
            parsed = keep((node.attrib.get("href") or "").strip())
            if not parsed:
                continue
            article_id, full = parsed
            title = _squash(
                node.attrib.get("title")
                or " ".join(_safe_css(node, "::text"))
                or _squash(" ".join(_safe_css(node, "img::attr(alt)")))
            )
            blob = _local_blob(
                node,
                title,
                " ".join(_safe_css(node, "img::attr(alt)")),
            )
            thumb = None
            for attr in ("data-original", "data-src", "src"):
                for value in _safe_css(node, f"img::attr({attr})"):
                    value = _strip_cdn_suffix((value or "").strip())
                    if value and not _is_bad_image(value):
                        thumb = _abs_url(value, page_url)
                        break
                if thumb:
                    break
            add(out, seen, article_id, full, urlsplit(full).netloc.lower(),
                title, blob, thumb, None)
        return out

    async def _external_search(self, number: str) -> tuple[list[dict], list[str]]:
        """配置里的备用搜索引擎（默认关闭）。"""
        engines = [t.strip() for t in (self._config.fallback_engines or "").split(",") if t.strip()]
        notes: list[str] = []
        if not engines:
            return [], notes
        target_host = urlsplit(self._config.base_url).netloc.lower()
        pattern = _code_pattern(number)
        for template in engines:
            url = template.format(q=quote(number), number=quote(number))
            text, err = await self._get(url)
            if err:
                notes.append(f"备用引擎 {template} 失败：{err}")
                continue
            if _is_challenge(text):
                notes.append(f"备用引擎 {template} 撞到人机验证")
                continue
            hits = [
                u for u in re.findall(r'https?://[^\s"\'<>()]+', text)
                if target_host in urlsplit(u).netloc.lower() and re.search(r"(\d{3,9})\.html", u)
            ]
            # 引擎摘要里未必带番号，这里只做域名筛选，番号对错交给详情页校验
            hits = list(dict.fromkeys(hits))
            if hits:
                self._log(f"备用引擎命中 {len(hits)} 条")
                return [
                    {"id": re.search(r"(\d{3,9})\.html", u).group(1), "url": u,
                     "host": urlsplit(u).netloc.lower(), "title": "", "thumb": None}
                    for u in hits[:5]
                ], notes
            notes.append(f"备用引擎 {template} 没有可用结果")
        return [], notes

    # ---------- 详情 ----------

    async def _fetch_detail(
        self,
        number: str,
        url: str,
        fallback_thumb: str | None,
        release: str | None = None,
    ):
        from parsel import Selector

        text, err = await self._get(url)
        if err:
            self._log(f"详情页失败：{url} -> {err}")
            return None
        if self._config.debug_save_pages:
            self._dump(f"{_safe_name(number)}.{_article_id(url)}.article.html", text)
        if _is_challenge(text):
            self._log(f"详情页撞到人机验证/反爬页：{url}")
            return None
        sel = Selector(text=text)
        meta = self._parse(number, url, sel, fallback_thumb, release)
        if meta is None:
            self._log(f"详情页解析失败（选择器命中见上一行）：{url}")
            return None
        self._log(
            f"命中 {number}: title={(meta.title or '')[:60]!r} release={meta.release} "
            f"runtime={meta.runtime} studio={meta.studio} tags={len(meta.tags)} "
            f"actors={len(meta.actors)} poster={len(meta.poster_urls)}"
        )
        return meta

    def _parse(
        self,
        number: str,
        url: str,
        sel,
        fallback_thumb: str | None,
        release: str | None = None,
    ):
        cfg = self._config

        # --- 番号校验（避免搜到同名不同号）---
        visible = _squash(" ".join(_safe_css(sel, "body ::text")))
        pattern = _code_pattern(number)
        title_hit = True
        if self._config.verify_number and pattern:
            title_hit = bool(pattern.search(visible))
            if not title_hit:
                self._log(f"详情页正文里找不到番号 {number}，判定为错配：{url}")
                return None

        # --- 标题 ---
        title = _first_text(sel, cfg.title_selector)
        if not title:
            title = _first_text(sel, "title::text")
        if title:
            title = _squash(title)
            title = re.sub(r"\s*[-|]\s*(supjav|SupJav).*$", "", title).strip() or title
        if not title:
            self._log(f"详情页没有标题：{url}")
            return None
        if cfg.strip_title_prefix:
            stripped = re.sub(r"^\s*(?:\[[^\]]*\]\s*)+", "", title).strip()
            title = stripped or title

        # --- 封面 ---
        cover = _first_image_source(sel, cfg.cover_selector, cfg.cover_allow_gif)
        if cover:
            cover = _abs_url(cover, url)
        if not cover and cfg.list_thumb_fallback and fallback_thumb:
            cover = _abs_url(fallback_thumb, url)
            self._log("封面取自搜索列表")
        if cover and not _looks_like_image(cover) and "?" not in cover:
            self._log(f"封面 URL 看着不像图片，仍然返回：{cover}")

        # --- 发布日期 ---
        # 详情页**没有**日期，优先用候选条目（搜索结果列表）带过来的那个。
        release_date = release or _norm_date(_first_text(sel, cfg.release_selector) or "")
        if not release_date and cfg.release_selector:
            release_date = _norm_date(visible)

        # --- 时长（本站没有，留着兜底）---
        runtime = _parse_runtime_minutes(visible)

        # --- 片商 / 女优 / 标签：选择器优先，正文正则兜底 ---
        labels = _label_map(visible)
        studio = None
        if cfg.include_studio:
            studio = _first_text(sel, cfg.maker_selector)
            if not studio:
                studio = labels.get("maker") or labels.get("studio")
        actors: list[str] = []
        if cfg.include_actors:
            actors = _all_texts(sel, cfg.cast_selector)
            if not actors:
                actors = _split_names(labels.get("cast", ""))
        tags: list[str] = []
        if cfg.include_tags:
            tags = _all_texts(sel, cfg.tags_selector)
            if not tags:
                tags = _split_names(labels.get("tags") or labels.get("genre") or "")

        # 输出封面命中诊断（调优选择器时最快信号）
        self._log_selectors(sel)

        drop = {t.strip().lower() for t in (cfg.tags_drop or "").split(",") if t.strip()}
        tags = [t for t in tags if t and t.lower() not in drop][: max(0, cfg.tags_max)]

        extras: list[str] = []
        if cfg.extras_selector:
            extras = [
                _abs_url(_strip_cdn_suffix(v.strip()), url)
                for v, _ in [
                    (v, None) for v in _safe_css(sel, f"{_bare(cfg.extras_selector)}::attr(data-src)")
                ]
                if v and not _is_bad_image(v)
            ]
            if not extras:
                extras = [
                    _abs_url(_strip_cdn_suffix(v.strip()), url)
                    for v in _safe_css(sel, f"{_bare(cfg.extras_selector)}::attr(data-original)")
                    if v and not _is_bad_image(v)
                ]
            if not extras:
                extras = [
                    _abs_url(_strip_cdn_suffix(v.strip()), url)
                    for v in _safe_css(sel, f"{_bare(cfg.extras_selector)}::attr(src)")
                    if v and not _is_bad_image(v)
                ]

        fields = _metadata_field_names()
        kwargs: dict[str, object] = {
            "number": number,
            "title": title,
            "source_url": url,
            "external_id": _article_id(url) or number,
        }
        if release_date:
            kwargs["release"] = release_date
        if runtime:
            kwargs["runtime"] = runtime
        if studio and "studio" in fields:
            kwargs["studio"] = studio
        if tags and "tags" in fields:
            kwargs["tags"] = tags
        if cover:
            if "poster_urls" in fields:
                kwargs["poster_urls"] = [cover]
            if "thumb_urls" in fields:
                kwargs["thumb_urls"] = [cover]
        if actors and "actors" in fields:
            # list[str] 必须经构造器传入：宿主的 field_validator 才会把字符串收成
            # FilmActor（pydantic 的属性赋值不跑校验器，事后 meta.actors = [...] 会留裸 str）
            kwargs["actors"] = actors  # type: ignore[assignment]
        if extras and "extrafanart" in fields:
            kwargs["extrafanart"] = extras  # type: ignore[assignment]
        return MediaMetadata(**kwargs)

    def _from_search(self, number: str, cand: dict):
        """详情页不可用时的最小元数据（标题 + 封面 + 日期）。"""
        title = (cand.get("title") or "").strip()
        thumb = cand.get("thumb")
        if not title and not thumb:
            return None
        if self._config.strip_title_prefix and title:
            title = re.sub(r"^\s*(?:\[[^\]]*\]\s*)+", "", title).strip() or title
        fields = _metadata_field_names()
        kwargs: dict[str, object] = {
            "number": number,
            "title": title or number,
            "source_url": cand.get("url"),
            "external_id": cand.get("id") or number,
        }
        if cand.get("date") and "release" in fields:
            kwargs["release"] = cand["date"]
        if thumb:
            if "poster_urls" in fields:
                kwargs["poster_urls"] = [thumb]
            if "thumb_urls" in fields:
                kwargs["thumb_urls"] = [thumb]
        return MediaMetadata(**kwargs)

    # ---------- 网络 ----------

    async def _get(self, url: str) -> tuple[str | None, str | None]:
        """带退避重试的 GET。

        404 不重试（确定无此番号）。**撞上 Cloudflare 挑战时会先过一次挑战
        （起本机浏览器拿 cf_clearance）再重试**，且这次过挑战不算重试次数。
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
                if status == 404:
                    return None, f"HTTP 404：{url}"
                if reason in ("cloudflare_challenge", "cloudflare_blocked") or status == 403:
                    challenged = True
                last_err = f"HTTP {status or '-'} {reason}"
            except Exception as exc:  # noqa: BLE001 - 任何异常都要落到诊断里
                last_err = f"{type(exc).__name__}: {exc}"

            if challenged and refresh_left > 0:
                refresh_left -= 1
                # clearance 绑 TLS 指纹、无法 HTTP 复用（solver.fd2ppv 实测），
                # 所以过挑战的正确姿势是「渲染目标页直接拿 HTML」，
                # 而不是「拿 cookie 回填会话再重试 HTTP」。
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

        supjav 全站在 Cloudflare 托管挑战后面，HTTP 直连永远 403；clearance
        又绑 TLS 指纹无法复用，所以唯一的路是「渲染页 → 直接解析渲染 DOM」
        （渲染 DOM 与服务端 HTML 同构，解析器的 CSS 选择器原样可用）。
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

    def _search_url(self, query: str) -> str:
        base = self._config.base_url.rstrip("/")
        lang = (self._config.lang_path or "").strip("/")
        root = f"{base}/{lang}" if lang else base
        path = (self._config.search_path or "/?s={q}").strip()
        if not path.startswith("/"):
            path = "/" + path
        url = root + path
        return url.replace("{q}", quote(query))

    def _article_url(self, article_id: str) -> str:
        base = self._config.base_url.rstrip("/")
        lang = (self._config.lang_path or "").strip("/")
        return (self._config.article_url_template or "{base}/{id}.html").replace(
            "{base}", base
        ).replace("{lang}", lang).replace("{id}", article_id)

    # ---------- 诊断 ----------

    def _miss(self, number: str, notes: list[str]):
        detail = "; ".join(notes) if notes else "没有任何可用来源"
        self._log(f"未命中 {number}：{detail}")
        if self._config.report_misses:
            raise SourceError(FailureReason.NO_USABLE_METADATA, detail=f"supjav: {detail}")
        return None

    def _log_selectors(self, sel) -> None:
        """打印每个选择器的命中数——站点换皮时这是最快的定位方式。"""
        cfg = self._config
        parts = []
        for name, selector in (
            ("title", cfg.title_selector),
            ("cover", cfg.cover_selector),
            ("release", cfg.release_selector),
            ("maker", cfg.maker_selector),
            ("cast", cfg.cast_selector),
            ("tags", cfg.tags_selector),
        ):
            counts = []
            for part in _split_selectors(selector)[:4]:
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

    # ---------- 已知 URL 缓存 / 手工索引 ----------

    def _index_path(self) -> Path:
        return self._debug_dir / "index.csv"

    def _cache_path(self) -> Path:
        return self._data_dir / "resolved.json"

    def _load_known(self) -> dict[str, dict]:
        """merge index.csv（手工）+ resolved.json（自动缓存），后者优先。"""
        out: dict[str, dict] = {}
        if self._config.index_file:
            try:
                for line in self._index_path().read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "," not in line:
                        continue
                    number, _, url = line.partition(",")
                    number, url = number.strip(), url.strip()
                    if number and url:
                        out[number] = {"url": url, "thumb": None}
            except Exception:  # noqa: BLE001 - 没有这个文件属正常
                pass
        if self._config.cache_resolved:
            try:
                raw = json.loads(self._cache_path().read_text(encoding="utf-8") or "{}")
                for number, value in (raw or {}).items():
                    if isinstance(value, str):
                        out[number] = {"url": value, "thumb": None}
                    elif isinstance(value, dict) and value.get("url"):
                        out[number] = {"url": value.get("url"), "thumb": value.get("thumb")}
            except Exception:  # noqa: BLE001
                pass
        return out

    def _remember(self, number: str, url: str, thumb: str | None) -> None:
        if not self._config.cache_resolved:
            return
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            raw: dict[str, object] = {}
            if self._cache_path().exists():
                try:
                    loaded = json.loads(self._cache_path().read_text(encoding="utf-8") or "{}")
                    if isinstance(loaded, dict):
                        raw = loaded
                except ValueError:
                    raw = {}
            raw[number] = {"url": url, "thumb": thumb}
            self._cache_path().write_text(
                json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001
            pass


def _safe_name(number: str) -> str:
    return re.sub(r"[^0-9A-Za-z._-]", "_", number or "") or "unknown"


def _article_id(url: str) -> str:
    m = re.search(r"(\d{3,9})\.html", url or "")
    return m.group(1) if m else ""


def _metadata_field_names() -> set[str]:
    """探测宿主 MediaMetadata 支持哪些字段（兼容 pydantic v1 / v2 与旧版 amane）。

    ``extrafanart`` / ``actors`` 在新版 SDK 里有，老版本没有。少了字段时跳过赋值，
    绝不因缺字段而崩。
    """
    try:
        fields = getattr(MediaMetadata, "model_fields", None)  # pydantic v2
        if callable(fields) or fields is None:
            fields = getattr(MediaMetadata, "__fields__", {})  # pydantic v1
        return set(fields.keys())
    except Exception:  # noqa: BLE001
        return set()


# ---------- 入口 ----------


class Plugin(FilmSourcePlugin):
    """放在 ``{数据目录}/plugins/sources/solver.supjav/`` 下的 plugin.py 必须导出此类。"""

    config_model: ClassVar[type[BaseModel]] = SupjavConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="solver.supjav",
            name="supjav.com (JAV 在线片库, solver/camofox)",
            version="0.3.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            # 本站收录有码 / 无码 / 中文字幕 / FC2 素人。
            # **想接到别的路由（chinese / amateur / hentai）就改这一行**，
            # 只声明不接路由不会被调用，反之没声明就在路由里选不到这个源。
            content_types=frozenset({"censored", "uncensored", "fc2"}),
            metadata_fields=frozenset(
                {
                    "title",
                    "actors",
                    "tags",
                    "release",
                    "studio",
                    "poster_urls",
                    "thumb_urls",
                    "source_url",
                }
            ),
            urls=(BASE, IMAGE_HOST),
            rate_limit=1.0,
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        if not isinstance(config, SupjavConfig):
            raise TypeError("unexpected config type")
        return SupjavProvider(context, config)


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
_USER = "solver.supjav"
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

    判定口径用插件主体的 ``_is_challenge``（标记集最全，含 recaptcha/hcaptcha/
    anomaly/各色错误码）。大页面豁免条件修正：CF 挑战页的变量名是
    ``window._cf_chl_opt``（单下划线）——旧版写成 ``__cf_chl_opt``（双下划线）
    永远匹配不到，导致 44KB 挑战页被豁免误判成正常页面（实测踩坑）。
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
