"""端到端冒烟测试: 按 Amane 的加载方式导入 nfo.local, 实例化并跑一次 fetch.

依赖 tests/_stub 里与 ``amane.plugin`` 同形的桩; 加载方式照抄
``src/amane/plugins/packaging.py::load_plugin_module`` (spec_from_file_location + 包搜索路径).
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent / "nfo.local"
STUB_DIR = HERE / "_stub"
MODULE_NAME = "amane_ext_nfo_dlocal"

sys.path.insert(0, str(STUB_DIR))

from amane.plugin import ConnectivityStatus, FetchOptions, PluginContext, SearchQuery, SkipReason  # noqa: E402

NFO = """<?xml version="1.0" encoding="UTF-8"?>
<movie>
  <plot><![CDATA[中文剧情<br>  <br>日本語のあらすじ<br>  <br>由 有道 提供翻译]]></plot>
  <originalplot><![CDATA[日本語のあらすじ]]></originalplot>
  <release>2024-05-01</release>
  <num>ABC-123</num>
  <title>ABC-123 テスト作品 CD1</title>
  <originaltitle>ABC-123 日本語タイトル</originaltitle>
  <runtime>120</runtime>
  <actor><name>三上悠亜</name><type>Actor</type></actor>
  <director>監督A</director>
  <rating>8.5</rating>
  <series>シリーズX</series>
  <studio>メーカー</studio>
  <publisher>レーベル</publisher>
  <tag>単体作品</tag>
  <tag>1080P</tag>
  <poster>https://example.test/p.jpg</poster>
  <javdbid>https://javdb.com/v/AbCd</javdbid>
</movie>
"""


NFO_FC2 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <premiered>2026-03-11</premiered>
  <release>2026-03-11</release>
  <num>fc2-ppv 4861886</num>
  <title>fc2-ppv 4861886</title>
  <originaltitle>fc2-ppv 4861886 超剛毛瘦身！作品名 | FC2電子市場</originaltitle>
  <runtime>92</runtime>
  <studio>FC2</studio>
  <maker>FC2</maker>
  <publisher>FC2</publisher>
  <label>FC2</label>
  <tag>AVC1</tag>
  <tag>FC2</tag>
  <tag>1080P</tag>
  <tag>中出</tag>
  <tag>无</tag>
  <tag>片商: FC2</tag>
  <cover>https://n1.example.test/cover.webp</cover>
  <javdbsearchid>fc2-ppv 4861886</javdbsearchid>
</movie>
"""


def load_plugin_module():
    """与主机同样的加载方式, 便于发现相对导入 / 模块命名问题."""
    sys.modules.pop(MODULE_NAME, None)
    for name in [key for key in sys.modules if key.startswith(f"{MODULE_NAME}.")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        MODULE_NAME,
        PLUGIN_DIR / "plugin.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


class PluginSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_plugin_module()
        self.plugin = self.module.Plugin()
        self.addCleanup(self._cleanup_modules)

    @staticmethod
    def _cleanup_modules() -> None:
        for name in [key for key in sys.modules if key.startswith(MODULE_NAME)]:
            del sys.modules[name]

    def _provider(self, **overrides: object):
        config = self.plugin.config_model(**overrides)
        context = PluginContext(source_id="nfo.local", data_dir=Path(tempfile.gettempdir()))
        return self.plugin.build(context, config)

    def test_descriptor_matches_directory(self) -> None:
        descriptor = self.plugin.descriptor()
        self.assertEqual(descriptor.id, "nfo.local")
        self.assertEqual(descriptor.id, PLUGIN_DIR.name)
        self.assertIn("film_metadata", descriptor.capabilities)
        self.assertEqual(descriptor.urls, ())
        self.assertIn("title", descriptor.metadata_fields)

    def test_connectivity_is_skipped_not_failed(self) -> None:
        outcome = asyncio.run(self._provider().check_connectivity())
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.status, ConnectivityStatus.SKIPPED)
        self.assertEqual(outcome.skip_reason, SkipReason.NO_HTTP_UPSTREAM)

    def test_fetch_maps_nfo_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABC-123 CD1.mp4"
            video.write_bytes(b"")
            (root / "ABC-123.nfo").write_text(NFO, encoding="utf-8")

            meta = asyncio.run(self._provider().fetch(SearchQuery("ABC-123", str(video))))
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(meta.number, "ABC-123")
        self.assertEqual(meta.title, "テスト作品")
        self.assertEqual(meta.plot, "中文剧情")
        self.assertEqual([actor.name for actor in meta.actors], ["三上悠亜"])
        self.assertEqual(meta.actors[0].gender, "female")
        self.assertEqual(meta.tags, ["単体作品"])
        self.assertEqual(meta.release, "2024-05-01")
        self.assertEqual(meta.runtime, 120)
        self.assertEqual(meta.score, 8.5)
        self.assertEqual(meta.studio, "メーカー")
        self.assertEqual(meta.publisher, "レーベル")
        self.assertEqual(meta.series, "シリーズX")
        self.assertEqual(meta.directors, ["監督A"])
        self.assertEqual(meta.poster_urls, ["https://example.test/p.jpg"])
        self.assertEqual(meta.external_id, "AbCd")
        self.assertEqual(meta.source_url, "https://javdb.com/v/AbCd")

    def test_fetch_without_nfo_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "ABC-123.mp4"
            video.write_bytes(b"")
            meta = asyncio.run(self._provider().fetch(SearchQuery("ABC-123", str(video))))
        self.assertIsNone(meta)

    def test_fetch_by_number_from_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ABC-123 テスト作品"
            folder.mkdir()
            (folder / "ABC-123.nfo").write_text(NFO, encoding="utf-8")
            provider = self._provider(lookup_roots=str(root), root_search_depth=1)
            meta = asyncio.run(provider.fetch(SearchQuery("ABC-123")))
            self.assertIsNotNone(meta)
            # 没有关联文件时也要保证在线来源拿不到的原标题能取到.
            self.assertEqual(meta.title if meta else None, "テスト作品")

    def test_prefer_original_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABC-123.mp4"
            video.write_bytes(b"")
            (root / "ABC-123.nfo").write_text(NFO, encoding="utf-8")
            provider = self._provider(prefer_original_title=True)
            meta = asyncio.run(provider.fetch(SearchQuery("ABC-123", str(video)), FetchOptions()))
        self.assertIsNotNone(meta)
        self.assertEqual(meta.title if meta else None, "日本語タイトル")

    def test_extra_tag_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABC-123.mp4"
            video.write_bytes(b"")
            (root / "ABC-123.nfo").write_text(NFO, encoding="utf-8")
            provider = self._provider(extra_tag_filter="単体作品")
            meta = asyncio.run(provider.fetch(SearchQuery("ABC-123", str(video))))
        self.assertEqual(meta.tags if meta else None, [])

    def test_title_equal_to_number_is_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "XYZ-9.mp4"
            video.write_bytes(b"")
            (root / "XYZ-9.nfo").write_text("<movie><title>XYZ-9</title></movie>", encoding="utf-8")
            meta = asyncio.run(self._provider().fetch(SearchQuery("XYZ-9", str(video))))
        self.assertIsNotNone(meta)
        self.assertIsNone(meta.title if meta else "x")

    def test_number_title_falls_back_to_originaltitle(self) -> None:
        """实测形态: <title> 就是番号, 真名在 <originaltitle>."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "fc2-ppv 4861886-C.mp4"
            video.write_bytes(b"")
            (root / "fc2-ppv 4861886-C.nfo").write_text(NFO_FC2, encoding="utf-8")
            meta = asyncio.run(self._provider().fetch(SearchQuery("FC2-4861886", str(video))))
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(meta.title, "超剛毛瘦身！作品名")
        self.assertEqual(meta.tags, ["中出"])
        self.assertIsNone(meta.external_id)
        self.assertEqual(meta.studio, "FC2")
        self.assertEqual(meta.thumb_urls, ["https://n1.example.test/cover.webp"])

    def test_cd_part_uses_sibling_nfo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fc2-ppv 4861886-C.nfo").write_text(NFO_FC2, encoding="utf-8")
            cd3 = root / "FC2PPV-4861886-3-C.MP4"
            cd3.write_bytes(b"")
            meta = asyncio.run(self._provider().fetch(SearchQuery("FC2-4861886", str(cd3))))
        self.assertIsNotNone(meta)
        self.assertEqual(meta.title if meta else None, "超剛毛瘦身！作品名")


    def test_local_images_become_localhost_urls(self) -> None:
        """本地图片经临时 http 服务变成 Amane 能下载的地址, 且本地优先于 nfo 里的在线图片."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABC-123 CD1.mp4"
            video.write_bytes(b"")
            (root / "ABC-123.nfo").write_text(NFO, encoding="utf-8")
            (root / "ABC-123 CD1-poster.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            (root / "ABC-123 CD1-thumb.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            meta = asyncio.run(self._provider().fetch(SearchQuery("ABC-123", str(video))))
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(len(meta.poster_urls), 2)
        self.assertTrue(meta.poster_urls[0].startswith("http://127.0.0.1:"))
        self.assertEqual(meta.poster_urls[1], "https://example.test/p.jpg")
        self.assertTrue(meta.thumb_urls[0].startswith("http://127.0.0.1:"))

    def test_local_images_can_be_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABC-123.mp4"
            video.write_bytes(b"")
            (root / "ABC-123.nfo").write_text(NFO, encoding="utf-8")
            (root / "ABC-123-poster.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            provider = self._provider(serve_local_images=False)
            meta = asyncio.run(provider.fetch(SearchQuery("ABC-123", str(video))))
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(meta.poster_urls, ["https://example.test/p.jpg"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
