"""浮窗播放器的本地演示服务器.

    python serve.py            # 默认 8765 端口
    python serve.py 9000

访问 http://127.0.0.1:8765/meta/1 即可（路径里带 /meta/<id> 才符合脚本的路由判断）。
支持 Range，拖拽进度条能正常定位。
"""

from __future__ import annotations

import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
#: 演示页在 /meta/1 下, 相对的 ../amane-float-player.user.js 会落到站点根
SCRIPT = ROOT.parent / "amane-float-player.user.js"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".vtt": "text/vtt; charset=utf-8",
    ".mp4": "video/mp4",
    ".css": "text/css; charset=utf-8",
}
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # 静音, 演示用
        pass

    def _resolve(self) -> Path:
        path = self.path.split("?", 1)[0]
        if path == "/amane-float-player.user.js":
            return SCRIPT
        if path.startswith("/meta/"):
            path = "/index.html"
        if path == "/":
            path = "/index.html"
        target = (ROOT / path.lstrip("/")).resolve()
        if ROOT not in target.parents and target != ROOT:
            return ROOT / "index.html"
        return target

    def _send_file(self, target: Path, with_body: bool) -> None:
        if not target.is_file():
            self.send_error(404, "not found")
            return
        data = target.read_bytes()
        # .user.js 用 text/plain: 油猴靠「纯文本页面里出现 ==UserScript==」弹安装条
        if target.name.endswith(".user.js"):
            content_type = "text/plain; charset=utf-8"
        else:
            content_type = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        total = len(data)
        header = self.headers.get("Range") or ""
        match = RANGE_RE.match(header.strip())
        if match and target.suffix.lower() == ".mp4":
            start = int(match.group(1) or 0)
            end = int(match.group(2)) if match.group(2) else total - 1
            end = min(end, total - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            chunk = data[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            if with_body:
                self.wfile.write(chunk)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if with_body:
            self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self._send_file(self._resolve(), True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._send_file(self._resolve(), False)


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    os.chdir(ROOT)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"演示页: http://127.0.0.1:{port}/meta/1")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
