from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from parsel import Selector
from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------
# 宿主 SDK：打包版（PyInstaller）里 amane.plugin 与 amane.plugins.api 是两个
# 不同的模块对象，直接 from amane.plugin import 会拿到另一个 FilmSourcePlugin，
# 于是加载时报 "must define a FilmSourcePlugin subclass named Plugin"。
# 所以按宿主 manager 自己的导入顺序排优先级，逐个 importlib.import_module。
# --------------------------------------------------------------------------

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

_API_PLAN = (
    ("amane.plugins.api", ("FilmSourcePlugin", "FilmSourceProvider", "PluginContext")),
    ("amane.plugins.models", ("SourceCapability", "SourceDescriptor")),
    ("amane.net.errors", ("FailureReason", "SourceError", "RequestError")),
    ("amane.net.http", ("WebClient",)),
    ("amane.crawlers.models", ("MediaMetadata", "SearchQuery", "FetchOptions")),
    ("amane.plugin", _SDK_API_NAMES),  # 兜底：作者 SDK 壳
)


def _load_host_api() -> tuple[dict[str, object], list[str], list[str]]:
    """按优先级凑齐插件 API，返回 (名字 -> 对象, 诊断行, 缺失的名字)。"""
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
    """把导入实况写进插件目录；任何异常都不允许影响加载。"""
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
            f"本插件用的 FilmSourcePlugin = {base!r}",
            f"宿主 manager 比对用的那个   = {canonical!r}",
            f"两者是同一对象              = {base is canonical}",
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

FilmSourcePlugin = _API["FilmSourcePlugin"]
FilmSourceProvider = _API["FilmSourceProvider"]
MediaMetadata = _API["MediaMetadata"]
SourceDescriptor = _API["SourceDescriptor"]
SourceError = _API["SourceError"]
FailureReason = _API["FailureReason"]
SourceCapability = _API["SourceCapability"]

# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------

BASE_URL = "https://fc2cmadb.com"
# FC2 番号 → 数字。容忍 FC2-PPV-3125926 / FC2-3125926 / FC2PPV 3125926
_FC2_RE = re.compile(r"^FC2(?:[-_\s]?PPV)?[-_\s]*(\d{4,9})$", re.I)

# Data-Page 抽取相关正则和函数
_DATA_PAGE_RE = re.compile(r'<script data-page="app" type="application/json">(.*?)</script>', re.S)

def _data_page(html: str) -> dict | None:
    m = _DATA_PAGE_RE.search(html or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None

def _article(html: str) -> dict | None:
    dp = _data_page(html)
    if not dp:
        return None
    props = dp.get("props")
    if not isinstance(props, dict):
        return None
    art = props.get("article")
    return art if isinstance(art, dict) else None


def _logged_in(html: str) -> bool | None:
    """从 data-page 里读登录态。

    - True：`props.auth.user` 为真（已登录）
    - False：`props.auth.user` 为 null（未登录，典型登录墙页）
    - None：页面连 data-page 都没有（纯 404 / 非 Inertia 页），无法就地判定。
    """
    dp = _data_page(html)
    if not isinstance(dp, dict):
        return None
    props = dp.get("props")
    if not isinstance(props, dict):
        return None
    auth = props.get("auth")
    if not isinstance(auth, dict):
        return None
    user = auth.get("user")
    return bool(user)

# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------


def _digits(number: str) -> str | None:
    """``FC2-PPV-3125926`` / ``FC2-3125926`` / ``3125926`` → ``"3125926"``。

    amane 在 fc2 路由里给的规范写法是 ``FC2-PPV-3125926`` 或 ``FC2-3125926``，
    而本站 URL 只认那串数字，所以全部归一成数字。
    """
    raw = (number or "").strip()
    if not raw:
        return None
    m = _FC2_RE.match(raw)
    if m:
        return m.group(1)
    # 已经只剩纯数字的情况
    if raw.isdigit() and 4 <= len(raw) <= 9:
        return raw
    # 兜底：取串里最后一段 4~9 位数字（FC2 番号数字位）
    tail = re.findall(r"\d{4,9}", raw.replace(" ", ""))
    return tail[-1] if tail else None


def _detail_url(digits: str, base: str = BASE_URL) -> str:
    """FC2 数字 → 详情页。本站 video_id 就是番号数字。"""
    return f"{base.rstrip('/')}/articles/{digits}"


def _root_auth_url(url: str) -> str:
    """从详情 URL 推导站根（用来读取始终携带 `auth.user` 的登录态页）。

    详情页可能是纯 404、读不到 data-page 时，跳到根路径读共享 props 里的登录态。
    """
    base = url.rsplit("/articles/", 1)[0] if "/articles/" in url else BASE_URL
    return base.rstrip("/") + "/"


def _urllib_get_text(url: str, *, cookies: dict | None = None,
                     headers: dict | None = None, timeout: float = 30.0) -> str:
    """自给自足的 urllib GET，绕开 amane 的 WebClient。

    amane 的 WebClient（curl_cffi 的 TLS 指纹）会被 fc2cmadb 误判成年龄验证，请求前就抛
    AGE_VERIFICATION，导致公开条目（4867210 这类本可快路径拿到的）也进不去。urllib 用
    系统 TLS（不伪装指纹）能稳定拿到本站正文，故 amane WebClient 误判时回退到这里。
    """
    import urllib.request as _ureq
    import urllib.error as _uerr
    h = dict(headers or {})
    if cookies:
        h["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    req = _ureq.Request(url, headers=h)
    try:
        with _ureq.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "ignore")
    except _uerr.HTTPError as e:
        raise SourceError(FailureReason.HTTP_ERROR, http_status=e.code,  # type: ignore[misc]
                          detail=url, url=url)
    except Exception as e:
        raise SourceError(FailureReason.NETWORK,  # type: ignore[misc]
                          detail=f"{url}: {type(e).__name__}: {e}", url=url)

# --------------------------------------------------------------------------
# 类型占位
# --------------------------------------------------------------------------

class Fc2CmDbConfig(BaseModel):  # type: ignore[misc]
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(default=BASE_URL, title="站点根地址", description="一般不用改。")
    detail_template: str = Field(default="{base}/articles/{digits}",
        title="详情页模板", description="支持 {base} / {digits} 占位。")
    use_http_client: bool = Field(default=True, title="先用 HTTP 直连",
        description="用缓存的登录 cookie 走 curl_cffi 直连；直连拿不到数据才起浏览器。")
    use_browser_fallback: bool = Field(default=True, title="camofox 兜底",
        description="直连失败/撞登录墙时调 camofox 反检测浏览器渲染抓取。")
    browser_path: str = Field(default="", title="浏览器路径（已废弃）",
        description="camofox 版不再查找本机浏览器；保留字段只为兼容旧配置。")
    browser_headless: bool = Field(default=False, title="无头模式（已废弃）",
        description="camofox 版忽略此选项；渲染方式由 camofox 服务端决定。")
    browser_attempts: int = Field(default=2, title="浏览器尝试次数",
        description="一次放行内顺序最多试几次（camofox 版沿用）。")
    refresh_cooldown: float = Field(default=20.0, title="失败冷却（秒）",
        description="全部尝试失败后，这段时间内不再重复调用 camofox。")
    session_ttl: float = Field(default=3600.0, title="会话有效期（秒）",
        description="缓存的登录 cookie 多久后视为过期、需要重新获取。")
    login_timeout: float = Field(default=60.0,
        title="登录墙等待超时（秒）", description="撞登录墙后等待登录态出现的最长时间；camofox 版靠粘贴 cookie，一般很快返回。")
    cookie: str = Field(default="", title="登录 cookie",
        description="整条已登录 Cookie 头（浏览器 F12 复制）。既供 HTTP 快路径直连，也会在渲染前导入 camofox 浏览器会话（配合 camofox API 密钥）。")
    user_agent: str = Field(default="", title="User-Agent",
        description="留空用会话里的 UA。")
    camofox_url: str = Field(default="http://127.0.0.1:9377", title="camofox 服务地址",
        description="camofox-browser 服务的 HTTP 地址；与 amane 同机时保持默认。")
    camofox_user_id: str = Field(default="", title="camofox 会话 ID",
        description="浏览器会话隔离 ID，登录 cookie 与持久化 profile 按它隔离；留空用插件 ID（solver.fc2cmadb）。")
    camofox_api_key: str = Field(default="",
        title="camofox API 密钥",
        description="填容器的 CAMOFOX_API_KEY：cookie 导入（登录态注入）与导出（HTTP 快路径复用）都必须带它。")
    include_tags: bool = Field(default=True, title="抓标签", description="是否抓取作品的标签信息")
    include_cover: bool = Field(default=True, title="抓封面", description="是否抓取作品的封面图片")
    include_actresses: bool = Field(default=True, title="抓女优",
        description="fc2cmadb 的女优是延迟加载的（Inertia deferred），需额外一次请求；关闭可省一次请求。")
    drop_writer_same_tag: bool = Field(default=True,
        title="去掉与片商同名的标签",
        description="本站会把片商名也塞进标签，开启则剔除避免和片商字段重复。")
    max_tags: int = Field(default=30, title="标签数量上限", description="0=不限，设置最大保留的标签数量")
    verify_number: bool = Field(default=True, title="校验番号",
        description="确认 article.video_id 与请求数字一致，防止拿到错误的作品条目。")
    retries: int = Field(default=3, title="重试次数", description="请求失败后的最大重试次数")
    report_misses: bool = Field(default=True, title="报告未命中原因", description="遇到未收录作品时是否上报原因")
    debug_dump: bool = Field(default=True, title="写调试日志", description="是否将调试信息写入日志文件")
    debug_save_pages: bool = Field(default=True, title="保存抓到的页面", description="是否将抓取到的页面内容保存到debug目录")


def _is_bad_image(url: str) -> bool:
    """挡掉图标 / 占位图 / 站点自己配错的 localhost og:image。"""
    if not url:
        return True
    low = url.lower()
    if low.startswith(("data:", "javascript:")):
        return True
    # 站点首页 og:image 是 https://localhost:3000/opengraph-image?...（配错）
    if "localhost" in low or "127.0.0.1" in low:
        return True
    for marker in ("/favicon", "/icon.svg", "/apple-icon", "logo", "/assets/"):
        if marker in low:
            return True
    return False


def _norm_duration(value) -> int | None:
    """'01:45:04' → 105；'28:44' → 28；'00:50' → 1；'90' → 90；非法/None → None。

    amane 要分钟。本站两段时长是 **分:秒（MM:SS）** 而非 H:MM——FC2 影片不可能 28 小时，
    旧逻辑把 '28:44' 当成 28 小时 44 分算出 1724 分钟是错的。秒段向上凑整到分，'00:xx'
    这类纯秒数也至少记 1 分，避免 runtime=0。
    """
    if isinstance(value, int):
        return value if value > 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    parts = [p for p in text.split(":")]
    try:
        if len(parts) == 3:                      # H:MM:SS
            h, m, s = (int(x) for x in parts)
            return h * 60 + m if h >= 0 and 0 <= m < 60 else None
        if len(parts) == 2:                      # MM:SS
            m, s = (int(x) for x in parts)
            if m < 0 or not (0 <= s < 60):
                return None
            mins = m if m > 0 else (1 if s > 0 else 0)  # 取分；纯秒数也至少记 1 分
            return mins if mins > 0 else None
        if text.isdigit():                       # 纯分钟
            return int(text) if int(text) > 0 else None
    except Exception:  # noqa: BLE001
        pass
    return None


def _parse_article(article: dict, cfg: "Fc2CmDbConfig") -> dict:
    title = (article.get("title") or "").strip() or None
    release = (article.get("release_date") or "").strip() or None
    runtime = _norm_duration(article.get("duration"))
    writer = article.get("writer") or {}
    studio = (writer.get("name") or "").strip() if isinstance(writer, dict) else None
    tags = []
    for t in article.get("tags") or []:
        if not isinstance(t, dict):
            continue
        name = (t.get("name") or "").strip()
        if name and name not in tags:
            tags.append(name)
    if cfg.drop_writer_same_tag and studio:
        tags = [t for t in tags if t != studio]
    if cfg.max_tags > 0:
        tags = tags[: cfg.max_tags]
    cover = (article.get("image_url") or "").strip() or None
    if cover and _is_bad_image(cover):
        cover = None
    ext = article.get("video_id")
    return {
        "title": title, "release": release, "runtime": runtime, "studio": studio,
        "tags": tags, "cover": cover,
        "external_id": str(ext) if ext is not None else None,
    }


class _SessionGate:
    """进程级会话 / 浏览器互斥协调器。跨 provider 实例共享。

    职责（与 supfc2 / fc2ppvdb 同一份实现，逐字复用）：
    * **单浏览器**：同一时刻只放行一个浏览器，避免并发时 20 个 Chrome 抢同
      一个 profile。
    * **会话共享**：谁过完了登录，登录 cookie 进进程级缓存，大家都在用。
    * **失败冷却**：一次放行内全部尝试失败后，一段时间内不再重复起浏览器，
      把原因老实报上去（宁可一起快速失败，也不要 20 个 Chrome 把机器拖死）。
    """

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        # 事件循环 → 锁。用弱引用，避免循环被回收后 key 残留（id 会被复用）。
        self._locks: weakref.WeakKeyDictionary[Any, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._sessions: dict[str, dict[str, Any]] = {}
        self._failed_at: dict[str, float] = {}
        # 每个会话键「是否已经为用户弹过一次登录窗口」。弹过一次且还没拿到会话的，
        # 后续同会话的 404/登录墙直接快速报「需先登录」，不再反复弹窗干等
        # （否则刮一大批「本站没有」的番号时，会在没登录状态下每个都弹一次浏览器）。
        self._login_prompted: set[str] = set()
        self.launches = 0
        self.reuses = 0
        self.already_open = 0  # 省下来的浏览器次数（差点又起一个）

    def lock_for_current_loop(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._mutex:
            lock = self._locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[loop] = lock
            return lock

    def session(self, key: str, ttl: float) -> dict[str, Any] | None:
        """取进程级缓存里仍然有效的会话；过期 / 不存在返回 None。"""
        with self._mutex:
            data = self._sessions.get(key)
        if not data or not data.get("cookie_header"):
            return None
        if time.time() - float(data.get("ts", 0)) > ttl:
            return None
        return dict(data)

    def any_session(self, key: str) -> dict[str, Any] | None:
        """不看有效期，取缓存里最新的那条（用来在冷却期搏一把）。"""
        with self._mutex:
            data = self._sessions.get(key)
        return dict(data) if data else None

    def publish(self, key: str, session: dict[str, Any]) -> None:
        """把一条新会话放进进程缓存（谁过完登录，大家都看得见）。

        登录成功 = 拿到会话了，清掉「已弹过登录窗」的标记，允许下次会话过期后重新弹。
        """
        with self._mutex:
            self._sessions[key] = dict(session)
            self._login_prompted.discard(key)

    def note_launch(self) -> None:
        with self._mutex:
            self.launches += 1

    def note_success(self, key: str) -> None:
        with self._mutex:
            self._failed_at.pop(key, None)
            self._login_prompted.discard(key)  # 登录成功也清掉「弹过一次」标记

    def login_prompted(self, key: str) -> bool:
        """这个会话键是否已经为用户弹过一次登录窗（且还没拿到会话）。"""
        with self._mutex:
            return key in self._login_prompted

    def note_login_prompt(self, key: str) -> None:
        """记一笔「已经为这个会话弹过登录窗」。"""
        with self._mutex:
            self._login_prompted.add(key)

    def note_reuse(self, spared: bool = False) -> None:
        with self._mutex:
            self.reuses += 1
            if spared:
                self.already_open += 1

    def cooldown_left(self, key: str, cooldown: float) -> float:
        with self._mutex:
            last = self._failed_at.get(key)
        if not last:
            return 0.0
        return max(0.0, cooldown - (time.time() - last))

    def note_failure(self, key: str) -> None:
        with self._mutex:
            self._failed_at[key] = time.time()

    def stats(self) -> tuple[int, int, int]:
        with self._mutex:
            return self.launches, self.reuses, self.already_open

    def reset(self) -> None:
        """测试用：清空进程级状态。"""
        with self._mutex:
            self._sessions.clear()
            self._failed_at.clear()
            self._login_prompted.clear()
            self.launches = self.reuses = self.already_open = 0


_GATE = _SessionGate()


class Fc2CmDbProvider(FilmSourceProvider):  # type: ignore[misc]
    """快路径：用缓存的登录 cookie 走 curl_cffi 直连详情页，解析出 MediaMetadata。

    本任务（T5）只实现「直连 + 解析」这一段；会话/浏览器的完整逻辑留给任务 6-7。
    """

    def __init__(self, context, config):
        self._ctx = context
        self._http = context.http_client
        self._cfg = config
        self._data_dir = Path(context.data_dir)
        self._debug_dir = self._data_dir / "debug"
        self._session: dict[Any, Any] = {}

    # ---------- 诊断：日志与存页，失败绝不干扰抓取 ----------

    def _log(self, line: str) -> None:
        if not self._cfg.debug_dump:
            return
        try:
            self._debug_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with (self._debug_dir / "debug.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] {line}\n")
        except Exception:  # noqa: BLE001
            pass

    def _dump(self, name: str, text: str) -> None:
        if not self._cfg.debug_save_pages:
            return
        try:
            self._debug_dir.mkdir(parents=True, exist_ok=True)
            (self._debug_dir / name).write_text(text or "", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    # ---------- 会话 / 请求 ----------

    def _default_ua(self) -> str:
        return self._cfg.user_agent.strip() or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

    def _cookie_header(self):
        return (self._session.get("cookie_header") or "").strip()

    def _cookie_dict(self):
        out = {}
        for part in self._cookie_header().split(";"):
            if "=" in part:
                k, _, v = part.partition("=")
                if k := k.strip(): out[k] = v.strip()
        manual = (self._cfg.cookie or "").strip()
        if manual:
            for part in manual.split(";"):
                if "=" in part:
                    k, _, v = part.partition("=")
                    if k := k.strip(): out[k] = v.strip()
        return out

    def _headers(self):
        ua = (self._session.get("user_agent") or self._cfg.user_agent or "").strip()
        return {"User-Agent": ua or self._default_ua(),
                "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8"}

    def _read_disk_session(self):
        path = self._data_dir / "session.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
        return data if isinstance(data, dict) and data.get("cookie_header") else None

    def _populate_session(self):
        """尽量把当前能用的会话装进 self._session：内存 → 磁盘；配置手填 cookie 作兜底种子。"""
        ttl = float(self._cfg.session_ttl)
        fresh = bool(self._cookie_header()) and time.time() - float(self._session.get("ts", 0)) <= ttl
        if fresh:
            return
        if self._cfg.cookie.strip():
            self._session = {"cookie_header": self._cfg.cookie.strip(),
                             "user_agent": self._cfg.user_agent.strip() or self._default_ua(),
                             "ts": time.time(), "manual": True}
            return
        disk = self._read_disk_session()
        if disk:
            self._session = disk

    def _write_session(self, session: dict[str, Any]) -> None:
        """原子落盘：先写临时文件再替换，避免别的进程读到半截 JSON。"""
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            path = self._data_dir / "session.json"
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            self._log(f"会话写盘失败：{exc}")

    def _is_login_wall(self, html: str) -> bool:
        # R2 裁定：只在页面根本拿不到 Inertia data-page 的 article 时才判登录墙。
        # 未收录页同样有 article 节点（title 为空），那种情况交给 fetch 按
        # NO_USABLE_METADATA 处理，绝不能因缺 title/video_id 就误判成登录墙。
        return _article(html) is None

    def _session_key(self) -> str:
        """会话缓存的进程级 key：用 data_dir 隔离，不同源目录各算各的。"""
        return str(self._data_dir)

    def _profile_dir(self) -> Path:
        """持久化浏览器 profile 目录：登录态（cookie/登录记录）跨重启保留。"""
        return self._data_dir / "browser-profile"

    async def _get_html(self, url: str) -> str:
        """取详情页正文。优先 amane WebClient；若它把 fc2cmadb 误判成年龄验证
        （AGE_VERIFICATION），回退自带的 urllib 直连（已证明可拿到公开条目的正文）。

        404 / 429 / 网络错误照常抛 SourceError（带 http_status），由调用方决定回退
        浏览器/报限流，不吞不改。
        """
        try:
            return await self._http.get_html(
                url, headers=self._headers(), cookies=self._cookie_dict())
        except SourceError as exc:  # type: ignore[misc]
            reason = getattr(exc, "reason", None)
            if reason != FailureReason.AGE_VERIFICATION:
                raise
            self._log(f"amane WebClient 把 fc2cmadb 误判为年龄验证（{exc}）→ 回退 urllib 直连")
            return _urllib_get_text(url, cookies=self._cookie_dict(),
                                    headers=self._headers())

    async def _fetch_actresses(self, url: str, version: str | None) -> list[dict[str, str]]:
        """用 Inertia deferred 部分请求拿女优列表（props.actresses）。

        fc2cmadb 的女优字段是延迟加载的：初始 data-page 只有 deferredProps 声明
        （如"actresses"），真正数据要靠带 ``X-Inertia-Partial-Data: actresses`` 的第二次
        请求。女优拿不到不阻塞刮削，返回空列表即可。返回女优名 str 列表（amane 的
        MediaMetadata 会把 list[str] 收成 FilmActor）。
        """
        if not version or not self._cfg.include_actresses:
            return []
        headers = dict(self._headers())
        headers.update({
            "X-Inertia": "true",
            "X-Inertia-Version": version,
            "X-Requested-With": "XMLHttpRequest",
            "X-Inertia-Partial-Component": "Articles/Show",
            "X-Inertia-Partial-Data": "actresses",
        })
        try:
            body = await asyncio.to_thread(
                _urllib_get_text, url, cookies=self._cookie_dict(), headers=headers)
            dp = json.loads(body or "{}")
            act = ((dp.get("props") or {}).get("actresses")) or []
            names = [str(a["name"]).strip()
                     for a in act if isinstance(a, dict) and (a.get("name") or "").strip()]
            if names:
                self._log(f"女优({len(names)}): " + ", ".join(names))
            return names
        except Exception as exc:  # noqa: BLE001
            self._log(f"拉取女优失败（不影响刮削）：{type(exc).__name__}: {exc}")
            return []

    async def _try_reuse(self, url: str, cached: dict[str, Any]) -> dict | None:
        """等锁期间别人已把会话回填进进程缓存：用它的 cookie 再取一次正文。

        复用时**不再起浏览器**，并登记一次"省下的浏览器"（GATE.already_open）。
        若缓存里的会话已被踢下线（cookie 失效），返回 None，由调用方退回正常起
        浏览器的放行流程。
        """
        self._log("等锁期间拿到会话，不起浏览器（进程级缓存复用）")
        _GATE.note_reuse(spared=True)
        self._session = dict(cached)  # 装进当前实例，直连时用它的 cookie/UA
        html = await self._get_html(url)
        if self._is_login_wall(html):
            self._log("进程缓存会话已失效，仍需起浏览器")
            return None
        return {"html": html,
                "cookie_header": cached.get("cookie_header") or "",
                "user_agent": cached.get("user_agent") or self._default_ua(),
                "reused": True}

    async def _go_browser(self, url) -> dict:
        """起持久化 profile 的 Chrome 拿 auth + cookie；一次放行内按 browser_attempts 顺序重试。

        - 全程持有进程级互斥锁，同一时刻只放行一个浏览器。
        - 冷却期内（上一次整轮失败后 refresh_cooldown 秒内）不再重复起浏览器，
          直接把原因报上去——宁可一起快速失败，也不要把机器拖死。
        - 全部尝试成功后调用方拿到的 result 含 {html, cookies, cookie_header, user_agent…}。
        """
        cfg = self._cfg
        key = self._session_key()
        lock = _GATE.lock_for_current_loop()
        async with lock:
            # 双检：等锁期间别人可能已把登录态回填进进程缓存——这种情况下直接复用，
            # 不再起一个新的浏览器（"一批只起一个浏览器"的硬保证）。会话仍有效就复用，
            # 若缓存会话已失效则退回正常起浏览器的放行流程。
            cached = _GATE.session(key, float(cfg.session_ttl))
            if cached:
                reused = await self._try_reuse(url, cached)
                if reused is not None:
                    return reused
            left = _GATE.cooldown_left(key, float(cfg.refresh_cooldown))
            if left > 0:
                self._log(f"浏览器流程刚失败过，冷却中（还剩 {left:.0f}s）")
                raise SourceError(FailureReason.UNEXPECTED,  # type: ignore[misc]
                                  detail=f"{url}: 浏览器冷却中，稍后再试", url=url)
            # 已经为这个会话弹过一次登录窗、又还没拿到会话 → 不再反复弹窗。
            # 每次放行内 retries 是顺序尝试（不在此块内），所以只拦「下一个请求
            # 又要起浏览器」的情况，保证一批未收录番号不轰炸用户。
            if _GATE.login_prompted(key):
                self._log("已为新登录弹过一次窗且未拿到会话 → 不再重复弹，报需先登录")
                raise SourceError(FailureReason.AGE_VERIFICATION,  # type: ignore[misc]
                                  detail=f"{url}: 需要先登录 fc2cmadb 才能刮取（本次已弹过一次登录窗）",
                                  url=url)
            _GATE.note_login_prompt(key)
            profile = self._profile_dir()
            profile.mkdir(parents=True, exist_ok=True)  # 持久！登录态跨重启保留
            attempts = max(1, int(cfg.browser_attempts))
            last_error: SourceError | None = None
            for _ in range(attempts):
                try:
                    result = await asyncio.to_thread(
                        browser_auth_fetch, url, profile_dir=profile,
                        browser_path=cfg.browser_path.strip() or None,
                        headless=cfg.browser_headless,
                        login_timeout=float(cfg.login_timeout),
                        log_path=self._debug_dir / "camofox.log",
                        diag=[],
                        camofox_url=(cfg.camofox_url or "").strip(),
                        camofox_user_id=(cfg.camofox_user_id or "").strip(),
                        camofox_api_key=(cfg.camofox_api_key or "").strip(),
                        login_cookie=(cfg.cookie or "").strip(),
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log(f"浏览器异常：{type(exc).__name__}: {exc}")
                    last_error = SourceError(FailureReason.NETWORK,  # type: ignore[misc]
                                             detail=f"{url}: 浏览器异常：{exc}", url=url)
                    continue
                if result.get("decided_absent"):
                    self._log("浏览器已登录确认该条目不存在 → 按未收录处理（不再弹登录）")
                    # 会话其实有效：回填复用 + 清掉「弹过窗」标记（publish 内部 discard），
                    # 后续不在的番号可复用该会话直接判 not_found，不再起浏览器 / 卡标记。
                    session = {"cookie_header": result.get("cookie_header")
                               or (self._session or {}).get("cookie_header", "") or "",
                               "user_agent": result.get("user_agent") or self._default_ua(),
                               "ts": time.time()}
                    _GATE.publish(key, session)
                    self._session = session
                    self._write_session(session)
                    raise SourceError(FailureReason.NO_USABLE_METADATA,  # type: ignore[misc]
                                      detail=f"{url}: fc2cmadb 中不存在该条目（已登录确认）",
                                      url=url)
                if not result.get("ok"):
                    self._dump("loginwall.last.html", result.get("raw_html") or "")
                    last_error = SourceError(FailureReason.AGE_VERIFICATION,  # type: ignore[misc]
                                             detail=f"{url}: 弹出浏览器后未能在 "
                                                    f"{cfg.login_timeout:.0f}s 内登录",
                                             url=url)
                    continue
                _GATE.note_success(key)
                return result
            # 整轮全部失败：记冷却，再把最后一次的原因抛上去
            _GATE.note_failure(key)
            raise last_error if last_error else SourceError(
                FailureReason.AGE_VERIFICATION,  # type: ignore[misc]
                detail=f"{url}: 浏览器尝试耗尽", url=url)

    async def _browser_fetch_article(self, url) -> str:
        """快路径拿不到数据时，走持久化浏览器；成功则回填会话缓存并返回解析用 HTML。"""
        if not self._cfg.use_browser_fallback:
            raise SourceError(FailureReason.NO_USABLE_METADATA,  # type: ignore[misc]
                              detail=f"{url}: 未开浏览器兜底", url=url)
        result = await self._go_browser(url)
        session = {"cookie_header": result["cookie_header"],
                   "user_agent": result.get("user_agent") or self._default_ua(),
                   "ts": time.time()}
        self._session = session
        _GATE.publish(self._session_key(), session)
        self._write_session(session)
        self._log("已通过浏览器取得登录会话并回填 session.json")
        return result["html"]

    def _detail_url(self, digits: str) -> str:
        tpl = self._cfg.detail_template.strip() or "{base}/articles/{digits}"
        return tpl.format(base=self._cfg.base_url.rstrip("/"), digits=digits)

    async def _get(self, url: str, *, allow_retry: bool = True) -> str:
        retries = max(1, int(self._cfg.retries))
        for attempt in range(retries):
            self._populate_session()
            try:
                text = await self._get_html(url)
            except SourceError as exc:  # type: ignore[misc]
                status = getattr(exc, "http_status", None)
                if status == 429:
                    # fc2cmadb 对并发突发限流（429），这是「歇一会儿就恢复」的软限流；
                    # 公开条目（如 4867210 这类素人号）在并发批量里也常被误伤成 429。
                    # 正确做法是快路径退避重试、等它喘过气再取正文——直接报限流，或
                    # 把整批全送进串行浏览器闸门，都会让一个本可刮到的公开番号失败。
                    if allow_retry and attempt < retries - 1:
                        self._log(f"快路径 HTTP 429（突发限流），退避重试 {attempt + 1}/{retries}")
                        await asyncio.sleep(random.uniform(1.2, 2.5))
                        continue
                    raise SourceError(FailureReason.RATE_LIMITED,  # type: ignore[misc]
                                      detail=f"{url}: HTTP 429 限流", url=url)
                # fc2cmadb 会把「登录才能看」的视频对匿名/无会话客户端伪装成 404
                # （真实站点里 4302474 这类番号在已登录浏览器可见，匿名却 404）。
                # 所以撞到 404 不能直接判 not_found，先回落已登录浏览器看真伪；
                # 浏览器也拿不到 article 时，才由它/上层报未收录。
                if status == 404 and allow_retry:
                    self._log("HTTP 404 → 可能是登录隐藏条目，回落浏览器兜底")
                    return await self._browser_fetch_article(url)
                raise
            if self._is_login_wall(text):
                self._dump("loginwall.html", text)
                if allow_retry:
                    return await self._browser_fetch_article(url)  # 任务 7 接线
                raise SourceError(FailureReason.AGE_VERIFICATION,  # type: ignore[misc]
                                  detail=f"{url}: 登录墙（未登录或 cookie 失效）", url=url)
            return text
        raise SourceError(FailureReason.NETWORK,  # type: ignore[misc]
                          detail=f"{url}: 重试耗尽", url=url)

    # ---------- 抓取入口 ----------

    async def fetch(self, query, options=None):
        number = (getattr(query, "number", "") or "").strip()
        self._log(f"=== 开始 {number} data_dir={self._data_dir}")
        digits = _digits(number)
        if not digits:
            self._log(f"番号解析不出 FC2 数字：{number!r}")
            return None
        url = self._detail_url(digits)
        try:
            html = await self._get(url)
        except SourceError:  # type: ignore[misc]
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError(FailureReason.NETWORK,  # type: ignore[misc]
                              detail=f"{url}: {type(exc).__name__}: {exc}", url=url)
        self._dump(f"{digits}.html", html)
        art = _article(html)
        if not art:
            raise SourceError(FailureReason.NO_USABLE_METADATA,  # type: ignore[misc]
                              detail=f"{url}: 页面里没有 article", url=url)
        if self._cfg.verify_number and str(art.get("video_id")) != str(digits):
            self._log(f"番号校验失败：video_id={art.get('video_id')} 期望 {digits}")
            raise SourceError(FailureReason.NO_USABLE_METADATA,  # type: ignore[misc]
                              detail=f"{url}: 取到的是别的番号", url=url)
        data = _parse_article(art, self._cfg)
        if not data["title"]:
            if self._cfg.report_misses:
                raise SourceError(FailureReason.NO_USABLE_METADATA,  # type: ignore[misc]
                                  detail=f"{url}: 没有标题（可能未收录）", url=url)
            return None
        if self._cfg.include_actresses:
            dp = _data_page(html)
            version = (dp or {}).get("version")
            data["actors"] = await self._fetch_actresses(url, version)
        return self._build_meta(number, digits, url, data)

    def _build_meta(self, number, digits, url, data):
        kwargs = {"number": number, "title": data["title"], "release": data["release"],
                  "runtime": data["runtime"], "studio": data["studio"],
                  "tags": data["tags"], "source_url": url, "external_id": digits}
        if self._cfg.include_cover and data.get("cover"):
            kwargs["poster_urls"] = [data["cover"]]
            kwargs["thumb_urls"] = [data["cover"]]
        if data.get("actors"):
            kwargs["actors"] = data["actors"]
        meta = MediaMetadata(**kwargs)  # type: ignore[misc]
        self._log(f"命中 {number}: title={data['title']!r} release={data['release']} "
                  f"runtime={data['runtime']} studio={data['studio']} tags={len(data['tags'])}")
        return meta

class Plugin(FilmSourcePlugin):  # type: ignore[misc]
    config_model = Fc2CmDbConfig
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(  # type: ignore[misc]
            id="solver.fc2cmadb", name="FC2CMADB (fc2cmadb.com, camofox)", version="0.2.2",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"fc2"}),
            urls=(BASE_URL,), rate_limit=1.0,
            metadata_fields=frozenset({"title","release","runtime","studio","tags",
                                        "actors","poster_urls","thumb_urls","source_url","external_id"}),
        )
    def build(self, context, config):  # type: ignore[misc]
        return Fc2CmDbProvider(context, config)


# --------------------------------------------------------------------------
# camofox-browser 客户端（替代原「本机 Chrome + 手写 CDP」浏览器模块）
#
# fc2cmadb.com：详情页登录才可见（对匿名伪装 404），且整站可能挂 Cloudflare。
# 原实现在本机拉起有头 Chrome，靠「用户在窗口里手动登录」拿登录态——amane
# 跑在 Armbian 容器里既没有 Chrome 也没有窗口，整段是死代码。
#
# camofox 版的登录策略因此不同：**没有交互式登录**，登录态来自插件设置里
# 粘贴的「登录 cookie」（用户在自己浏览器的 F12 里复制整条 Cookie 头）：
#   1. 渲染前把 cookie 解析成 Playwright 格式，经
#      POST /sessions/:userId/cookies（Bearer CAMOFOX_API_KEY）注入 camofox
#      会话——persistence 持久化，之后每次渲染自动携带；
#   2. 渲染完成后经 GET /sessions/:userId/storage_state 导出会话全部 cookie，
#      回填给调用方（_go_browser 写 session.json），此后 HTTP 快路径直连可用。
#
# 页面判定复用原 CDP 版的 PROBE 表达式（hasPage / loggedIn / status / article），
# 判定树逐条对齐：有 data-page 即拿到页面；Inertia Error status=404 → 条目
# 不存在（decided_absent）；无 data-page 时跳站根读 auth.user 区分登录墙与
# not_found；未登录在 camofox 里等不来人工登录，提示粘贴 cookie 后快速失败。
# --------------------------------------------------------------------------

_CAMOFOX_DEFAULT_URL = "http://127.0.0.1:9377"
_CAMOFOX_DEFAULT_USER = "solver.fc2cmadb"

# 语言无关 + 多语言的挑战判定（与 solver.fd2ppv v0.3.1 同一套）。
# 以 title 多语言词为主判定，全文只留「窄标记」——⚠ 不能用 "challenge-platform"
# 当全文标记：CF 通过挑战后的正常页面也含该遥测脚本引用，宽标记会把真实
# 页面误判成挑战页、丢掉已拿到的数据。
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


class CamofoxClient:
    """camofox-browser REST API 的同步薄封装（在 to_thread 线程里调用）。"""

    def __init__(self, base_url: str, user_id: str, timeout: float = 90.0) -> None:
        self._base = (base_url or _CAMOFOX_DEFAULT_URL).rstrip("/")
        self._user = user_id or _CAMOFOX_DEFAULT_USER
        self._timeout = timeout

    def _request(self, method: str, path: str, payload: dict | None = None,
                 headers: dict | None = None, timeout: float | None = None) -> dict:
        opener = build_opener(ProxyHandler({}))  # 内网服务，绕过环境代理
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(self._base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        with opener.open(request, timeout=timeout or self._timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace") or "{}")

    def open_tab_blank(self) -> str:
        data = self._request("POST", "/tabs", {"userId": self._user, "sessionKey": self._user})
        tab_id = data.get("tabId")
        if not tab_id:
            raise CamofoxError(f"camofox 建标签失败: {data}")
        return str(tab_id)

    def evaluate(self, tab_id: str, expression: str, timeout: float = 30.0):
        data = self._request(
            "POST", f"/tabs/{quote(tab_id)}/evaluate",
            {"userId": self._user, "expression": expression}, timeout=timeout)
        if data.get("error"):
            raise CamofoxError(f"evaluate 失败: {data['error']}")
        return data.get("result")

    def navigate_via_js(self, tab_id: str, url: str) -> None:
        self.evaluate(tab_id, f"location.assign({json.dumps(url)}); 'nav-ok'", timeout=20)

    def close_tab(self, tab_id: str) -> None:
        try:
            self._request("DELETE", f"/tabs/{quote(tab_id)}?userId={quote(self._user)}", timeout=15)
        except Exception:  # noqa: BLE001 - 由 camofox 空闲回收兜底
            pass

    @staticmethod
    def parse_cookie_header(header: str, domain: str) -> list[dict]:
        """「k=v; k=v」Cookie 头 → Playwright cookie 数组（同名保留最后一条）。

        用户从浏览器 F12 复制的串不带 domain，统一打到站点根域；串里可能混有
        其它域的同名 cookie（如两条 cf_clearance），同名取最后一个出现的值。
        """
        out: dict[str, dict] = {}
        for part in (header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if not name:
                continue
            out[name] = {"name": name, "value": value,
                         "domain": domain, "path": "/"}
        return list(out.values())

    def import_cookies(self, cookies: list[dict], api_key: str) -> dict:
        """把登录 cookie 注入 camofox 会话（敏感端点，必须 Bearer key）。"""
        data = self._request(
            "POST", f"/sessions/{quote(self._user)}/cookies",
            {"cookies": cookies[:500]},
            headers={"Authorization": f"Bearer {(api_key or '').strip()}"},
            timeout=30)
        if not data.get("ok"):
            raise CamofoxError(f"cookie 导入失败: {data}")
        return data

    def export_cookies(self, api_key: str) -> list[dict]:
        """导出会话全部 cookie（storage_state，Bearer key）；失败返回空。"""
        key = (api_key or "").strip()
        if not key:
            return []
        try:
            data = self._request(
                "GET", f"/sessions/{quote(self._user)}/storage_state",
                headers={"Authorization": f"Bearer {key}"}, timeout=30)
        except Exception:  # noqa: BLE001
            return []
        items = data.get("cookies")
        if not isinstance(items, list):
            return []
        return [c for c in items if isinstance(c, dict) and c.get("name")]


# 与原 CDP 版逐字对齐的页面探测表达式：PROBE 返回
# {hasPage, loggedIn, status, article(JSON 字符串), ok}
_PROBE_EXPR = (
    "(() => { const el=document.querySelector('script[data-page=\"app\"]');"
    " const hasPage=!!el;"
    " if(!el) return JSON.stringify({ok:false,authed:false,hasPage:false,loggedIn:null,status:null});"
    " try{const d=JSON.parse(el.textContent);"
    "   const props=(d&&d.props)||null;"
    "   const auth=(props&&props.auth)||null;"
    "   const loggedIn=!!(auth&&auth.user);"
    "   const status=(props&&props.status!=null)?props.status:null;"
    "   const a=(props&&props.article)||null;"
    "   const has=!!a;"
    "   const ok=has&& !!(a.title||a.video_id);"
    "   return JSON.stringify({ok:ok, authed:has, loggedIn:loggedIn,"
    "     hasPage:hasPage, status:status, article: has? el.textContent : null});"
    " }catch(e){ return JSON.stringify({ok:false,authed:false,loggedIn:null,"
    "   hasPage:hasPage, status:null, err:String(e)});}"
    " })()"
)


def _wait_page_state(client: CamofoxClient, tab_id: str, url: str,
                     probe_timeout: float, diag: list[str]) -> dict:
    """assign 导航到 url 后轮询 PROBE，返回最后一轮的探测 dict。

    与 fd2ppv 同一套防早退：location.href 离开 about:blank 才开始认页面；
    挑战页（looks_blocked）在超时内持续等待（CF 可能自动放行）。
    """
    client.navigate_via_js(tab_id, url)
    deadline = time.time() + probe_timeout
    last: dict = {}
    retried = False
    while time.time() < deadline:
        time.sleep(1.2)
        try:
            state = client.evaluate(
                tab_id,
                "JSON.stringify({href: location.href,"
                " html: document.documentElement.outerHTML})")
        except Exception:  # noqa: BLE001 - 导航中执行上下文短暂失效
            continue
        if not state:
            continue
        try:
            page = json.loads(state) if isinstance(state, str) else (state or {})
        except ValueError:
            continue
        href = str(page.get("href") or "")
        html = str(page.get("html") or "")
        if href == "about:blank" or not html:
            continue  # 导航尚未发生
        # PROBE 只在有 data-page 的页面上有意义；挑战页/裸 404 直接记下来
        try:
            last = json.loads(client.evaluate(tab_id, _PROBE_EXPR) or "{}")
        except Exception:  # noqa: BLE001
            last = {}
        last["_html"] = html
        last["_href"] = href
        if looks_blocked(html):
            # 挑战页：PROBE 不会有 hasPage，等 CF 放行；过半时长重导航一次
            if not retried and (time.time() - (deadline - probe_timeout)) >= probe_timeout * 0.55:
                retried = True
                diag.append("挑战卡住 → 重新导航一次")
                try:
                    client.navigate_via_js(tab_id, url)
                except Exception:  # noqa: BLE001
                    pass
            continue
        if last.get("hasPage") or last.get("status") is not None:
            return last
    return last


def browser_auth_fetch(url, *, profile_dir, browser_path=None, headless=False,
                       proxy=None, login_timeout=60.0, log_path=None, diag=None,
                       camofox_url="", camofox_user_id="", camofox_api_key="",
                       login_cookie="") -> dict:
    """经 camofox 打开 url，拿含 article 的 data-page（登录态靠导入的 cookie）。

    返回与原 CDP 版同形：{"html", "cookies", "cookie_header", "user_agent",
    "url", "ok", "raw_html", "diag", "decided_absent"}。
    """
    diag = diag if diag is not None else []
    client = CamofoxClient(camofox_url, camofox_user_id,
                           timeout=max(30.0, float(login_timeout) + 30.0))
    diag.append(f"camofox={client._base} user={client._user}")

    tab_id: str | None = None
    last_html = ""
    authed = False
    decided_absent = False
    ua = None
    try:
        # 1) 登录 cookie 注入（有配置且带 key 才做；失败只记诊断，页面照渲染——
        #    公开条目不登录也能看）
        if (login_cookie or "").strip():
            cookies = client.parse_cookie_header(login_cookie, ".fc2cmadb.com")
            if (camofox_api_key or "").strip():
                try:
                    data = client.import_cookies(cookies, camofox_api_key)
                    diag.append(f"登录 cookie 已导入会话（{data.get('count', len(cookies))} 条）")
                except Exception as exc:  # noqa: BLE001
                    diag.append(f"cookie 导入失败（未配 key 或 key 不符？）：{exc}")
            else:
                diag.append("配置了登录 cookie 但未填 camofox_api_key → 无法导入浏览器会话")
        else:
            diag.append("未配置登录 cookie：公开条目可直接抓，登录条目会撞登录墙")

        tab_id = client.open_tab_blank()

        # 2) 渲染 + PROBE 判定（判定树与原 CDP 版对齐）
        state = _wait_page_state(client, tab_id, url, float(login_timeout), diag)
        last_html = str(state.get("_html") or "")

        if state.get("hasPage") and not looks_blocked(last_html):
            authed = True  # 有 data-page 即拿到页面（原版语义，无论 article 是否为空）
        elif state.get("status") == 404:
            diag.append("Inertia Error 组件 status=404 → 判定为条目不存在（not_found）")
            decided_absent = True
        elif not state.get("hasPage"):
            # 详情页无 data-page（裸 404 / 挑战页残留）→ 跳站根读一次登录态再跳回
            root = _root_auth_url(url)
            diag.append(f"详情页无 data-page，跳转 {root} 探测是否已登录")
            try:
                root_state = _wait_page_state(client, tab_id, root, 20.0, diag)
                logged_in = root_state.get("loggedIn")
            except Exception:  # noqa: BLE001
                logged_in = None
            diag.append(f"站根登录态探测：loggedIn={logged_in} → 跳回详情页")
            if logged_in is True:
                state = _wait_page_state(client, tab_id, url, 15.0, diag)
                last_html = str(state.get("_html") or "")
                if state.get("hasPage") and not looks_blocked(last_html):
                    authed = True
                elif state.get("status") == 404:
                    decided_absent = True
                elif not state.get("hasPage"):
                    # 已登录却拿不到 article → 条目不存在
                    diag.append("登录态正常但无 article → 判定为条目不存在（not_found）")
                    decided_absent = True
            else:
                diag.append("未登录（登录墙）：请在插件设置粘贴登录 cookie（配合 camofox_api_key），"
                            "或开 camofox VNC 人工登录一次（persistence 会保住）")

        if authed and not last_html:
            try:
                last_html = client.evaluate(
                    tab_id, "document.documentElement.outerHTML") or ""
            except Exception:  # noqa: BLE001
                pass

        # 3) UA + cookie 导出（回填给 HTTP 快路径）
        try:
            ua = client.evaluate(tab_id, "navigator.userAgent")
        except Exception:  # noqa: BLE001
            pass
    finally:
        if tab_id:
            client.close_tab(tab_id)

    cookies = client.export_cookies(camofox_api_key)
    if cookies:
        diag.append(f"会话 cookie 导出 {len(cookies)} 条")
    else:
        diag.append("会话 cookie 未导出（未配 camofox_api_key 或导出失败）")
    header = "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name"))
    ok = authed and last_html and (_article(last_html) is not None)
    return {"html": last_html if ok else None, "ok": ok, "cookies": cookies,
            "cookie_header": header, "user_agent": ua, "url": url,
            "raw_html": last_html, "diag": diag, "decided_absent": decided_absent}

