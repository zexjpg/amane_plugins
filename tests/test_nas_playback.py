"""nas.local：字幕发现与转换、probe / resolve / subtitle 的端到端测试.

加载方式照抄宿主 ``src/amane/plugins/packaging.py::load_plugin_module``
(``spec_from_file_location`` + 包搜索路径), 因此「相对导入能不能跑通」也在测试范围内。
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent / "nas.local"
STUB_DIR = HERE / "_stub"
MODULE_NAME = "amane_ext_nas_dlocal"

sys.path.insert(0, str(STUB_DIR))

from amane.plugin import (  # noqa: E402
    EmptyPluginConfig,
    FilePlaybackTarget,
    PlaybackMediaFile,
    PlaybackQuery,
    PluginContext,
)

ASS_SAMPLE = """[Script Info]
Title: test

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.20,0:00:03.45,Default,,0,0,0,,{\\an8}first\\Nsecond
Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,text with, a comma
"""

SRT_SAMPLE = """1
00:00:01,000 --> 00:00:02,500
{\\an8}line with tag

2
00:00:03,000 --> 00:00:04,000
<Font Color=PINK>pink
"""


def load_plugin():
    entry = PLUGIN_DIR / "plugin.py"
    spec = importlib.util.spec_from_file_location(MODULE_NAME, entry, submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def run(coro):
    return asyncio.run(coro)


class Fixture:
    """一次性的临时目录, 结构与真实媒体库一致 (每部片一个文件夹)."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="nas-subs-")
        self.root = Path(self._tmp.name)

        series = self.root / "SERIES-1"
        series.mkdir()
        (series / "SERIES-1-cd1.mp4").write_bytes(b"\0" * 32)
        (series / "SERIES-1-cd1.chs.srt").write_text(SRT_SAMPLE, encoding="utf-8")
        (series / "SERIES-1-cd1.cht.ass").write_text(ASS_SAMPLE, encoding="utf-8")
        (series / "SERIES-1-cd2.mp4").write_bytes(b"\0" * 32)
        (series / "SERIES-1-cd2.chs.srt").write_text(SRT_SAMPLE, encoding="utf-8")
        (series / "random-name.vtt").write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\norphan\n", encoding="utf-8")
        (series / "SERIES-1-cd1.nfo").write_text("x", encoding="utf-8")
        (series / "SERIES-1-cd1.lrc").write_text("x", encoding="utf-8")

        # 两种语言共用 .chs 尾缀; .ass 实际是 UTF-16 编码的 SRT.
        two = self.root / "TWO-LANG"
        two.mkdir()
        (two / "TWO-LANG.mp4").write_bytes(b"\0" * 32)
        (two / "TWO-LANG.chs.srt").write_text(SRT_SAMPLE, encoding="utf-8")
        (two / "TWO-LANG.chs.ass").write_text("1\n00:00:03,000 --> 00:00:04,000\njapanese\n", encoding="utf-16")

        # GBK 编码 + 字幕放在 Subs/ 子目录.
        gbk = self.root / "MUH-1"
        gbk.mkdir()
        (gbk / "MUH-1.mp4").write_bytes(b"\0" * 32)
        (gbk / "Subs").mkdir()
        (gbk / "Subs" / "MUH-1.zh-CN.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n中文字幕测试\n", encoding="gbk")

        empty = self.root / "NO-SUB"
        empty.mkdir()
        (empty / "NO-SUB.mp4").write_bytes(b"\0" * 32)
        (empty / "empty.vtt").write_bytes(b"")

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def cleanup(self) -> None:
        self._tmp.cleanup()


class NasPluginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = load_plugin()
        cls.subs = sys.modules[f"{MODULE_NAME}.subtitles"]
        cls.provider = cls.module.Plugin().build_playback(
            PluginContext(source_id="nas.local", data_dir=Path(tempfile.gettempdir())), EmptyPluginConfig()
        )

    def setUp(self) -> None:
        self.fixture = Fixture()

    def tearDown(self) -> None:
        self.fixture.cleanup()

    # --- descriptor -------------------------------------------------------

    def test_descriptor_declares_playback_only(self) -> None:
        descriptor = self.module.Plugin.descriptor()
        self.assertEqual(descriptor.id, "nas.local")
        self.assertEqual(descriptor.capabilities, frozenset({"playback"}))

    # --- 字幕发现 ---------------------------------------------------------

    def test_language_tag_matching_and_episode_isolation(self) -> None:
        cd1 = self.fixture.path("SERIES-1", "SERIES-1-cd1.mp4")
        cd2 = self.fixture.path("SERIES-1", "SERIES-1-cd2.mp4")
        tracks1 = self.subs.discover(cd1)
        tracks2 = self.subs.discover(cd2)

        self.assertEqual([t.language for t in tracks1[:2]], ["zh-CN", "zh-TW"])
        self.assertTrue(all("cd2" not in str(t.path) for t in tracks1))
        self.assertTrue(all("cd1" not in str(t.path) for t in tracks2))

    def test_orphan_subtitle_is_listed_last(self) -> None:
        tracks = self.subs.discover(self.fixture.path("SERIES-1", "SERIES-1-cd1.mp4"))
        self.assertEqual(tracks[-1].tier, 2)
        self.assertEqual(tracks[-1].label, "random-name.vtt")
        self.assertEqual([t.path.suffix for t in tracks], [".srt", ".ass", ".vtt"])

    def test_subdirectory_and_language_code(self) -> None:
        tracks = self.subs.discover(self.fixture.path("MUH-1", "MUH-1.mp4"))
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].language, "zh-CN")
        self.assertEqual(tracks[0].path.suffix, ".srt")

    def test_no_subtitles_returns_empty(self) -> None:
        self.assertEqual(self.subs.discover(self.fixture.path("NO-SUB", "NO-SUB.mp4")), ())

    def test_same_language_tracks_are_not_merged(self) -> None:
        tracks = self.subs.discover(self.fixture.path("TWO-LANG", "TWO-LANG.mp4"))
        self.assertEqual(len(tracks), 2)
        self.assertEqual({t.language for t in tracks}, {"zh-CN"})

    # --- 格式转换 ---------------------------------------------------------

    def test_gbk_srt_decodes_and_converts(self) -> None:
        text = self.subs.to_vtt(self.fixture.path("MUH-1", "Subs", "MUH-1.zh-CN.srt"))
        self.assertTrue(text.startswith("WEBVTT"))
        self.assertIn("中文字幕测试", text)
        self.assertIn("00:00:01.000 --> 00:00:02.000", text)

    def test_ass_events_converted(self) -> None:
        text = self.subs.to_vtt(self.fixture.path("SERIES-1", "SERIES-1-cd1.cht.ass"))
        self.assertIn("00:00:01.200 --> 00:00:03.450", text)
        self.assertIn("first\nsecond", text)
        self.assertIn("text with, a comma", text)

    def test_utf16_file_misnamed_as_ass(self) -> None:
        text = self.subs.to_vtt(self.fixture.path("TWO-LANG", "TWO-LANG.chs.ass"))
        self.assertIn("00:00:03.000 --> 00:00:04.000", text)
        self.assertIn("japanese", text)

    def test_invalid_markup_stripped_but_basic_tags_kept(self) -> None:
        text = self.subs.to_vtt(self.fixture.path("SERIES-1", "SERIES-1-cd1.chs.srt"))
        self.assertNotIn("<Font", text)
        self.assertIn("pink", text)
        self.assertNotIn("{\\an8}", text)

    # --- probe / resolve / subtitle ---------------------------------------

    def test_probe_offers_and_subtitle_tracks(self) -> None:
        cd1 = self.fixture.path("SERIES-1", "SERIES-1-cd1.mp4")
        query = PlaybackQuery(
            metadata_id=1, number="SERIES-1", files=(PlaybackMediaFile(id=7, path=str(cd1)),)
        )
        offers = run(self.provider.probe(query))
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].key, "f7")
        self.assertEqual(offers[0].content_type, "video/mp4")
        self.assertIsNone(offers[0].unavailable)
        self.assertEqual([t.id for t in offers[0].subtitles], ["s0", "s1", "s2"])

    def test_probe_marks_unsupported_container_unavailable(self) -> None:
        avi = self.fixture.path("NO-SUB", "movie.avi")
        avi.write_bytes(b"\0" * 32)
        query = PlaybackQuery(metadata_id=2, number="X", files=(PlaybackMediaFile(id=9, path=str(avi)),))
        offers = run(self.provider.probe(query))
        self.assertIsNotNone(offers[0].unavailable)
        self.assertEqual(offers[0].subtitles, ())

    def test_probe_reports_missing_file(self) -> None:
        gone = self.fixture.path("NO-SUB", "gone.mp4")
        query = PlaybackQuery(metadata_id=3, number="Y", files=(PlaybackMediaFile(id=3, path=str(gone)),))
        offers = run(self.provider.probe(query))
        self.assertEqual(offers[0].unavailable, "文件不在磁盘上")

    def test_resolve_uses_selected_key_then_first_playable(self) -> None:
        cd1 = self.fixture.path("SERIES-1", "SERIES-1-cd1.mp4")
        avi = self.fixture.path("NO-SUB", "movie.avi")
        files = (
            PlaybackMediaFile(id=1, path=str(avi)),
            PlaybackMediaFile(id=2, path=str(cd1)),
        )
        query = PlaybackQuery(metadata_id=4, number="Z", files=files)
        target = run(self.provider.resolve(query))
        self.assertIsInstance(target, FilePlaybackTarget)
        self.assertEqual(Path(target.path), cd1)

        picked = PlaybackQuery(metadata_id=4, number="Z", files=files, selected_key="f1")
        picked_target = run(self.provider.resolve(picked))
        self.assertEqual(Path(picked_target.path), avi)

    def test_subtitle_body_differs_between_tracks(self) -> None:
        cd1 = self.fixture.path("SERIES-1", "SERIES-1-cd1.mp4")
        query = PlaybackQuery(
            metadata_id=5, number="SERIES-1", files=(PlaybackMediaFile(id=7, path=str(cd1)),), selected_key="f7"
        )
        simplified = run(self.provider.subtitle(query, "s0"))
        traditional = run(self.provider.subtitle(query, "s1"))
        self.assertTrue(simplified.startswith("WEBVTT"))
        self.assertTrue(traditional.startswith("WEBVTT"))
        self.assertNotEqual(simplified, traditional)

    def test_subtitle_rejects_unknown_track_id(self) -> None:
        cd1 = self.fixture.path("SERIES-1", "SERIES-1-cd1.mp4")
        query = PlaybackQuery(
            metadata_id=6, number="SERIES-1", files=(PlaybackMediaFile(id=7, path=str(cd1)),), selected_key="f7"
        )
        self.assertIsNone(run(self.provider.subtitle(query, "s9")))
        self.assertIsNone(run(self.provider.subtitle(query, "../etc/passwd")))


if __name__ == "__main__":
    unittest.main()
