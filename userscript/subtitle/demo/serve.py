"""外挂字幕脚本的本地演示/自测服务器.

    python serve.py            # 默认 8766

访问 http://127.0.0.1:8766/meta/1 就能看到一块「假详情页」，脚本会像在真 Amane 上一样
识别码流、填番号、画字幕层。

它顺便解决了三件在真实环境里难以离线验证的事：
  1. /__proxy  把跨域请求转到服务端去发（模拟 GM_xmlhttpRequest）
  2. 页面里注入 GM_xmlhttpRequest 垫片，这样不用装油猴也能直接 <script src> 加载脚本

注意: 这只是测试脚手架, 不参与生产.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT.parent / "amane-subtitle.user.js"
#: 演示视频复用浮窗播放器那份；仓库里与本地工程的相对位置不同, 按候选找第一个存在的
SAMPLE_CANDIDATES = (
    ROOT.parent.parent / "demo" / "sample.mp4",
    ROOT.parent.parent / "userscript" / "demo" / "sample.mp4",
)
SAMPLE = next((p for p in SAMPLE_CANDIDATES if p.exists()), SAMPLE_CANDIDATES[0])

MEDIA = {
    "id": 1,
    "library_id": 3,
    "path": "/cd2/115/JAV/FC2/FC2-4024599/FC2-4024599.mp4",
    "size": 2839823807,
    "status": "scraped",
    "has_subtitle": False,
    "metadata_id": 867,
}
STREAMS = {
    "items": [
        {
            "source_id": "nas.local",
            "key": "f1",
            "name": "本机文件 · FC2-4024599.mp4",
            "content_type": "video/mp4",
            "seekable": True,
            "available": True,
            "detail": None,
            "href": "/api/playback/nas.local/1/streams/f1",
            "subtitles": [],
        }
    ]
}
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}\n")

    # ------------------------------------------------------------ 发送

    def _json(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data: bytes, ctype: str, code: int = 200, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------ 路由

    def _query(self) -> dict:
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        query = self._query()

        if path in ("/", "/meta/1", "/meta/2"):
            return self._bytes((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/amane-subtitle.user.js":
            return self._bytes(SCRIPT.read_bytes(), "text/plain; charset=utf-8")
        if path == "/api/media/1":
            return self._json(MEDIA)
        if path == "/api/playback/nas.local/1/streams":
            return self._json(STREAMS)
        if path == "/api/playback/nas.local/1/streams/f1":
            return self._serve_video()
        if path == "/srt":
            return self._bytes(SAMPLE_SRT.read_bytes(), "text/plain; charset=utf-8")
        if path == "/__proxy":
            return self._proxy(query.get("url", ""), None)
        self._json({"error": "not found " + path}, 404)

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        query = self._query()
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""

        if path == "/__proxy":
            return self._proxy(query.get("url", ""), body)
        self._json({"error": "not found " + path}, 404)

    # ------------------------------------------------------------ 具体实现

    def _serve_video(self) -> None:
        data = SAMPLE.read_bytes()
        total = len(data)
        match = RANGE_RE.match((self.headers.get("Range") or "").strip())
        if not match:
            return self._bytes(data, "video/mp4", 200, {"Accept-Ranges": "bytes"})
        start = int(match.group(1) or 0)
        end = int(match.group(2)) if match.group(2) else total - 1
        end = min(end, total - 1)
        if start > end:
            return self._bytes(b"", "video/mp4", 416, {"Content-Range": f"bytes */{total}"})
        chunk = data[start : end + 1]
        return self._bytes(
            chunk,
            "video/mp4",
            206,
            {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{total}"},
        )

    def _proxy(self, url: str, body: bytes | None) -> None:
        """服务端代发: 绕开 CORS, 模拟 GM_xmlhttpRequest 的跨域能力."""
        if not url:
            return self._json({"error": "缺少 url"}, 400)
        headers = {}
        raw_headers = self.headers.get("X-Proxy-Headers")
        if raw_headers:
            try:
                headers = {k: v for k, v in json.loads(raw_headers).items()}
            except Exception:  # noqa: BLE001
                headers = {}
        request = urllib.request.Request(url, data=body, method=self.command, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=25) as resp:
                data = resp.read()
                return self._bytes(data, resp.headers.get("Content-Type") or "application/octet-stream", resp.status)
        except urllib.error.HTTPError as exc:
            data = exc.read()
            return self._bytes(data, exc.headers.get("Content-Type") or "text/plain", exc.code)
        except Exception as exc:  # noqa: BLE001
            return self._json({"error": f"{type(exc).__name__}: {exc}"}, 502)


SAMPLE_SRT = ROOT / "sample.srt"


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    if not SAMPLE.exists():
        print(f"缺少演示视频: {SAMPLE}", file=sys.stderr)
    print(f"演示页 http://127.0.0.1:{port}/meta/1", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
