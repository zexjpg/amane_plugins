"""本地图片发现与临时图片服务的测试 (纯标准库, 不依赖 Amane/pydantic)."""

from __future__ import annotations

import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "nfo.local"
sys.path.insert(0, str(PLUGIN_DIR))

from images import LocalImageServer, cd_base, find_cd_siblings, find_images  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64 + b"\xff\xd9"


class FindImagesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _write(self, relative: str, data: bytes = JPEG) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_picks_stem_prefixed_poster_first(self) -> None:
        self._write("poster.jpg")
        stem_poster = self._write("ABC-123-C-poster.jpg")
        found = find_images(self.root, ["ABC-123-C"])
        self.assertEqual(found["poster"], stem_poster)

    def test_falls_back_to_plain_poster(self) -> None:
        poster = self._write("poster.jpg")
        found = find_images(self.root, ["ABC-123-C"])
        self.assertEqual(found["poster"], poster)

    def test_thumb_fanart_and_extrafanart(self) -> None:
        thumb = self._write("abc-thumb.jpg")
        fanart = self._write("abc-fanart.jpg")
        first = self._write("extrafanart/01.jpg")
        self._write("extrafanart/02.png")
        found = find_images(self.root, ["abc"])
        self.assertEqual(found["thumb"], thumb)
        self.assertEqual(found["fanart"], fanart)
        self.assertEqual(found["extrafanart"], [first, self.root / "extrafanart" / "02.png"])

    def test_extrafanart_limit(self) -> None:
        for index in range(5):
            self._write(f"extrafanart/{index}.jpg")
        found = find_images(self.root, ["abc"], max_extrafanart=2)
        self.assertEqual(len(found["extrafanart"]), 2)

    def test_no_images(self) -> None:
        found = find_images(self.root, ["abc"])
        self.assertIsNone(found["poster"])
        self.assertEqual(found["extrafanart"], [])

    def test_cd_base(self) -> None:
        self.assertEqual(cd_base("FC2-1619971-C-cd2"), "FC2-1619971-C")
        self.assertEqual(cd_base("abc-cd1"), "abc")
        self.assertIsNone(cd_base("FC2-1619971-C"))

    def test_cd_siblings_collect_fanarts(self) -> None:
        first = self._write("abc-cd1-fanart.jpg")
        second = self._write("abc-cd2-fanart.jpg")
        self._write("abc-cd1-poster.jpg")
        self._write("other-cd1-fanart.jpg")
        found = find_cd_siblings(self.root, "abc-cd1")
        self.assertEqual(found, [first, second])

    def test_cd_siblings_fall_back_to_posters(self) -> None:
        poster = self._write("abc-cd2-poster.jpg")
        found = find_cd_siblings(self.root, "abc-cd1")
        self.assertEqual(found, [poster])


class LocalImageServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.file = self.root / "poster.jpg"
        self.file.write_bytes(JPEG)
        self.server = LocalImageServer(0)
        self.addCleanup(self.server.close)

    def _get(self, url: str) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_serves_registered_file(self) -> None:
        url = self.server.url_for(self.file)
        self.assertIsNotNone(url)
        assert url is not None
        status, body = self._get(url)
        self.assertEqual(status, 200)
        self.assertEqual(body, JPEG)

    def test_missing_file_has_no_url(self) -> None:
        self.assertIsNone(self.server.url_for(self.root / "nope.jpg"))

    def test_bad_token_rejected(self) -> None:
        url = self.server.url_for(self.file)
        assert url is not None
        prefix, _, rest = url.partition("/i/")
        token, _, tail = rest.partition("/")
        bad = f"{prefix}/i/{token[:-1]}0/{tail}"
        status, _ = self._get(bad)
        self.assertEqual(status, 403)

    def test_unregistered_file_rejected(self) -> None:
        other = self.root / "secret.jpg"
        other.write_bytes(JPEG)
        url = self.server.url_for(self.file)
        assert url is not None
        prefix, _, rest = url.partition("/i/")
        token, _, _tail = rest.partition("/")
        from urllib.parse import quote

        forged = f"{prefix}/i/{token}/{quote(str(other), safe='')}"
        status, _ = self._get(forged)
        self.assertEqual(status, 403)

    def test_shared_server_across_calls(self) -> None:
        url1 = self.server.url_for(self.file)
        url2 = self.server.url_for(self.file)
        self.assertEqual(url1, url2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
