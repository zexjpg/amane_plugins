"""把 NFO 同目录的本地图片交给 Amane 的下载通道.

Amane 的图片入口只接受 http(s) 地址 (``ResourceStore.resolve_source``), 本地路径进不来.
这里起一个**只监听 127.0.0.1** 的临时 HTTP 服务, 由插件把本地文件映射成地址, 交给刮削期的
``materialize_images`` 下载进 ``resources`` 目录 —— 图片一旦入库, 后续显示走的是本地副本,
与本服务是否还在无关.

服务只服务「被 url_for() 登记过的文件」, 且路径里带随机 token: 同机其它程序既猜不到地址,
也拿不到未登记的文件.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

_LOG = logging.getLogger("amane.plugin.nfo_local")

PREFIX = "/i/"
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
POSTER_NAMES = ("poster", "cover", "folder")
THUMB_NAMES = ("thumb",)
FANART_NAMES = ("fanart", "backdrop")


def _list_files(directory: Path) -> dict[str, Path]:
    entries: dict[str, Path] = {}
    try:
        with os.scandir(directory) as iterator:
            for entry in iterator:
                try:
                    if entry.is_file():
                        entries[entry.name.casefold()] = Path(entry.path)
                except OSError:
                    continue
    except OSError:
        pass
    return entries


def _pick(
    entries: dict[str, Path],
    stems: list[str],
    names: tuple[str, ...],
    suffixes: tuple[str, ...] = IMAGE_SUFFIXES,
) -> Path | None:
    """按「{视频名}-poster.jpg」→「poster.jpg」的顺序找同名图片 (不区分大小写)."""
    for stem in stems:
        for name in names:
            for suffix in suffixes:
                hit = entries.get(f"{stem}-{name}{suffix}".casefold())
                if hit is not None:
                    return hit
    for name in names:
        for suffix in suffixes:
            hit = entries.get(f"{name}{suffix}".casefold())
            if hit is not None:
                return hit
    return None


def _find_subdir(directory: Path, name: str) -> Path | None:
    try:
        with os.scandir(directory) as iterator:
            for entry in iterator:
                try:
                    if entry.is_dir() and entry.name.casefold() == name:
                        return Path(entry.path)
                except OSError:
                    continue
    except OSError:
        pass
    return None


def find_images(
    directory: Path,
    stems: list[str],
    *,
    max_extrafanart: int = 10,
) -> dict[str, object]:
    """找 MDCx 写在视频旁边的图片: ``{stem}-poster.jpg`` / ``poster.jpg`` 等."""
    entries = _list_files(directory)
    extra: list[Path] = []
    if max_extrafanart > 0:
        extra_dir = _find_subdir(directory, "extrafanart")
        if extra_dir is not None:
            extra = [
                item
                for name, item in sorted(_list_files(extra_dir).items())
                if name.endswith(IMAGE_SUFFIXES)
            ][:max_extrafanart]
    return {
        "poster": _pick(entries, stems, POSTER_NAMES),
        "thumb": _pick(entries, stems, THUMB_NAMES),
        "fanart": _pick(entries, stems, FANART_NAMES),
        "extrafanart": extra,
    }


_CD_STEM_RE = re.compile(r"^(?P<base>.+?)[\s._-]*cd[\s._-]*\d+$", re.IGNORECASE)


def cd_base(stem: str) -> str | None:
    """``FC2-1619971-C-cd2`` -> ``FC2-1619971-C``; 不是分集命名时返回 ``None``."""
    match = _CD_STEM_RE.match(stem)
    return match.group("base") if match is not None else None


def find_cd_siblings(directory: Path, stem: str, *, limit: int = 8) -> list[Path]:
    """同一番号其它分集的图片.

    多 CD 的 nfo 各自带一套图, 但它们在 Amane 里归到同一条元数据; 刮哪一集就只能看到那一集的图,
    所以把兄弟分集的背景图收进 extrafanart, 让分集图能共存.
    """
    base = cd_base(stem)
    if base is None:
        return []
    base_cf = base.casefold()
    fanarts: list[Path] = []
    posters: list[Path] = []
    for name, path in sorted(_list_files(directory).items()):
        if not name.endswith(IMAGE_SUFFIXES):
            continue
        stem_part = name.rsplit(".", 1)[0]
        if stem_part == base_cf or not stem_part.startswith(base_cf) or "cd" not in stem_part:
            continue
        if stem_part.endswith("-fanart"):
            fanarts.append(path)
        elif stem_part.endswith("-poster"):
            posters.append(path)
    chosen = fanarts or posters
    return chosen[:limit]


class _Handler(BaseHTTPRequestHandler):
    server_version = "nfo-local"
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名约定
        server: _Server = self.server  # type: ignore[assignment]
        if not self.path.startswith(PREFIX):
            self._empty(404)
            return
        token, _, encoded = self.path[len(PREFIX) :].partition("/")
        if not secrets.compare_digest(token, server.token):
            self._empty(403)
            return
        try:
            target = Path(unquote(encoded)).resolve(strict=True)
        except (OSError, RuntimeError):
            self._empty(404)
            return
        if target not in server.allowed:
            # 只服务登记过的文件: 即使 token 泄露, 也拿不到目录里的其它东西.
            self._empty(403)
            return
        try:
            body = target.read_bytes()
        except OSError:
            self._empty(404)
            return
        mime, _ = mimetypes.guess_type(target.name)
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _empty(self, code: int) -> None:
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: object) -> None:
        """默认实现往 stderr 打一行一个请求; Amane 的日志不需要这个噪音."""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], token: str, allowed: set[Path]) -> None:
        super().__init__(address, _Handler)
        self.token = token
        self.allowed = allowed


class LocalImageServer:
    """惰性启动的本机图片服务; 端口 0 表示由系统分配."""

    def __init__(self, port: int = 0) -> None:
        self._port = port
        self._lock = threading.Lock()
        self._server: _Server | None = None
        self._token = secrets.token_urlsafe(9)
        self._allowed: set[Path] = set()

    @property
    def running(self) -> bool:
        return self._server is not None

    def url_for(self, path: Path) -> str | None:
        """登记一个文件并返回它的地址; 文件不存在或服务起不来时返回 ``None``."""
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not resolved.is_file():
            return None
        with self._lock:
            if self._server is None and not self._start():
                return None
            assert self._server is not None
            self._allowed.add(resolved)
            port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}{PREFIX}{self._token}/{quote(str(resolved), safe='')}"

    def close(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001 - 关闭失败不该影响进程退出
                pass

    def _start(self) -> bool:
        try:
            server = _Server(("127.0.0.1", self._port), self._token, self._allowed)
        except OSError as exc:
            _LOG.warning("local image server failed to bind 127.0.0.1:%d: %s", self._port, exc)
            return False
        self._server = server
        thread = threading.Thread(target=server.serve_forever, name="nfo-local-images", daemon=True)
        thread.start()
        _LOG.info("local image server listening on 127.0.0.1:%d", server.server_address[1])
        return True
