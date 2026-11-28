"""nfo.local 的离线单元测试: 只覆盖不依赖 Amane / pydantic 的两层 (解析 + 定位).

运行: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "nfo.local"
sys.path.insert(0, str(PLUGIN_DIR))

from locator import (  # noqa: E402
    NfoLocator,
    clean_title,
    http_url,
    id_from_url,
    is_number_like,
    number_key,
    strip_number_prefix,
)
from nfo_parser import clean_tags, decode_nfo, parse_nfo  # noqa: E402

MDCX_NFO = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <plot><![CDATA[中文剧情第一段<br>  <br>日本語のあらすじ<br>  <br>由 有道 提供翻译]]></plot>
  <originalplot><![CDATA[日本語のあらすじ]]></originalplot>
  <release>2024-05-01</release>
  <num>ABC-123</num>
  <title>ABC-123 テスト作品 CD1</title>
  <runtime>120</runtime>
  <actor>
    <name>三上悠亜</name>
    <type>Actor</type>
  </actor>
  <actor>
    <name>桃乃木かな</name>
    <type>Actor</type>
  </actor>
  <director>監督A</director>
  <director>監督B</director>
  <rating>8.5</rating>
  <series>シリーズX</series>
  <studio>メーカー</studio>
  <publisher>レーベル</publisher>
  <tag>単体作品</tag>
  <tag>1080P</tag>
  <tag>中文字幕</tag>
  <tag>三上悠亜</tag>
  <tag>演员: 三上悠亜</tag>
  <poster>https://example.test/p.jpg?a=1&amp;b=2</poster>
  <cover>https://example.test/c.jpg</cover>
  <javdbid>https://javdb.com/v/AbCd</javdbid>
</movie>
"""

MALFORMED_NFO = """<movie>
<num>SSIS-001</num>
<title>SSIS-001 タイトル
<plot>無碼 中出し<br>２行目
<actor>
<name>女優A</name>
</actor>
<genre>巨乳</genre>
<genre>単体作品</genre>
<premiered>2023/6/5</premiered>
<runtime>1:58:00</runtime>
<rating>85</rating>
<studio>メーカーA
</movie>
"""


class ParseMdcxNfoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = parse_nfo(MDCX_NFO)
        self.assertIsNotNone(self.data)

    def test_title_kept_raw_and_stripped_by_mapping(self) -> None:
        # 解析层保留 MDCx 原样 ("番号 标题 CD1"), 由映射层去掉番号与分集后缀.
        self.assertEqual(self.data.title, "ABC-123 テスト作品 CD1")
        self.assertEqual(strip_number_prefix(self.data.title, "ABC-123"), "テスト作品")

    def test_plot_restores_newlines_and_drops_translation_note(self) -> None:
        # 原文段落被 MDCx 重复写入 plot, 读取时要去掉; 翻译注记同样丢弃.
        self.assertEqual(self.data.plot, "中文剧情第一段")
        self.assertEqual(self.data.original_plot, "日本語のあらすじ")

    def test_actors_have_no_type_pollution(self) -> None:
        self.assertEqual(self.data.actors, ["三上悠亜", "桃乃木かな"])

    def test_tags_drop_technical_and_pseudo(self) -> None:
        self.assertEqual(self.data.tags, ["単体作品"])

    def test_scalars(self) -> None:
        self.assertEqual(self.data.release, "2024-05-01")
        self.assertEqual(self.data.runtime, 120)
        self.assertEqual(self.data.score, 8.5)
        self.assertEqual(self.data.studio, "メーカー")
        self.assertEqual(self.data.publisher, "レーベル")
        self.assertEqual(self.data.series, "シリーズX")
        self.assertEqual(self.data.directors, ["監督A", "監督B"])

    def test_image_urls_are_unescaped(self) -> None:
        self.assertEqual(self.data.poster, "https://example.test/p.jpg?a=1&b=2")
        self.assertEqual(self.data.thumb, "https://example.test/c.jpg")

    def test_external_id(self) -> None:
        self.assertEqual(self.data.external_ids.get("javdbid"), "https://javdb.com/v/AbCd")
        self.assertEqual(id_from_url("https://javdb.com/v/AbCd"), "AbCd")


class ParseMalformedNfoTest(unittest.TestCase):
    """真实 nfo 里存在未闭合标签和裸 & 号; 解析器必须照常给出已有字段."""

    def setUp(self) -> None:
        self.data = parse_nfo(MALFORMED_NFO)
        self.assertIsNotNone(self.data)

    def test_number_and_title_survive_unclosed_tags(self) -> None:
        self.assertEqual(self.data.number, "SSIS-001")
        self.assertEqual(self.data.title, "SSIS-001 タイトル")

    def test_plot_survives_nesting(self) -> None:
        self.assertEqual(self.data.plot, "無碼 中出し\n２行目")

    def test_genre_is_used_when_tag_missing(self) -> None:
        self.assertEqual(self.data.tags, ["巨乳", "単体作品"])

    def test_release_and_runtime_normalized(self) -> None:
        self.assertEqual(self.data.release, "2023-06-05")
        self.assertEqual(self.data.runtime, 118)

    def test_percentage_rating(self) -> None:
        self.assertEqual(self.data.score, 8.5)

    def test_actor_from_broken_block(self) -> None:
        self.assertEqual(self.data.actors, ["女優A"])


class ParseEdgeCaseTest(unittest.TestCase):
    def test_empty_document_returns_none(self) -> None:
        self.assertIsNone(parse_nfo(""))
        self.assertIsNone(parse_nfo("<movie></movie>"))

    def test_plain_kodi_nfo(self) -> None:
        data = parse_nfo("<movie><title>Plain</title><genre>Drama</genre><genre>Romance</genre></movie>")
        self.assertIsNotNone(data)
        self.assertEqual(data.title, "Plain")
        self.assertIsNone(data.number)
        self.assertEqual(data.tags, ["Drama", "Romance"])

    def test_runtime_seconds_converted(self) -> None:
        data = parse_nfo("<movie><title>T</title><runtime>7200</runtime></movie>")
        self.assertEqual(data.runtime, 120)

    def test_gbk_fallback(self) -> None:
        raw = "<movie><title>中文标题</title></movie>".encode("gb18030")
        self.assertIsNone(decode_nfo(raw, ["utf-8-sig"]))
        self.assertIn("中文标题", decode_nfo(raw, ["utf-8-sig", "gb18030"]) or "")

    def test_clean_tags_keeps_unknown_words(self) -> None:
        self.assertEqual(clean_tags(["NTR", "4K", "巨乳"]), ["NTR", "巨乳"])

    def test_clean_tags_drops_codec_and_placeholders(self) -> None:
        self.assertEqual(clean_tags(["AVC1", "HEV1", "无", "巨乳"]), ["巨乳"])

    def test_clean_tags_drops_number_prefix(self) -> None:
        # FC2-xxxx 的 nfo 里常带一个 FC2 标签, 与番号重复
        self.assertEqual(clean_tags(["FC2", "个人拍摄"], number="FC2-4853229"), ["个人拍摄"])
        self.assertEqual(clean_tags(["FC2", "个人拍摄"], number="fc2-ppv 4853229"), ["个人拍摄"])
        # 别的番号不受影响
        self.assertEqual(clean_tags(["ABC", "巨乳"], number="ABC-123"), ["巨乳"])

    def test_plot_truncated_at_paragraph(self) -> None:
        plot = "第一段" * 30 + "\n\n" + "第二段" * 60
        data = parse_nfo(f"<movie><plot>{plot}</plot></movie>", plot_max_chars=120)
        self.assertIsNotNone(data)
        self.assertLessEqual(len(data.plot or ""), 122)
        self.assertTrue((data.plot or "").endswith("…"))

    def test_series_skips_actor_set(self) -> None:
        nfo = (
            "<movie><num>FC2-1</num><title>FC2-1 标题</title>"
            "<actor><name>架纯</name></actor>"
            "<set><name>架纯</name></set>"
            "<set><name>FC2系列</name></set></movie>"
        )
        data = parse_nfo(nfo)
        self.assertIsNotNone(data)
        self.assertEqual(data.series, "FC2系列")


class StripNumberPrefixTest(unittest.TestCase):
    def test_prefix_removed(self) -> None:
        self.assertEqual(strip_number_prefix("ABC-123 タイトル", "ABC-123"), "タイトル")

    def test_lookalike_number_untouched(self) -> None:
        self.assertEqual(strip_number_prefix("ABC-1234 タイトル", "ABC-123"), "ABC-1234 タイトル")

    def test_title_equal_to_number_returns_empty(self) -> None:
        # 空串表示「这条标题没有信息量」, 由映射层回退到 originaltitle.
        self.assertEqual(strip_number_prefix("ABC-123", "ABC-123"), "")

    def test_cd_suffix_removed(self) -> None:
        self.assertEqual(strip_number_prefix("ABC-123 作品 CD2", "ABC-123"), "作品")

    def test_fc2_notation_mismatch(self) -> None:
        # nfo 写 fc2-ppv 4861886, Amane 的番号是 FC2-4861886.
        self.assertEqual(strip_number_prefix("fc2-ppv 4861886 作品名", "FC2-4861886"), "作品名")

    def test_number_key_equivalence(self) -> None:
        for variant in ("fc2-ppv 4861886", "FC2PPV-4861886", "FC2-4861886", "fc2 ppv 4861886"):
            self.assertEqual(number_key(variant), "FC24861886")

    def test_is_number_like(self) -> None:
        self.assertTrue(is_number_like("fc2-ppv 4861886", "FC2-4861886"))
        self.assertTrue(is_number_like("FC2PPV-4861886-C", "FC2-4861886"))
        self.assertFalse(is_number_like("fc2-ppv 4861886 作品名", "FC2-4861886"))
        self.assertFalse(is_number_like("", "FC2-4861886"))

    def test_clean_title_drops_site_suffix(self) -> None:
        self.assertEqual(
            clean_title("fc2-ppv 4861886 作品名 | FC2電子市場", "fc2-ppv 4861886"),
            "作品名",
        )

    def test_clean_title_strips_doubled_number(self) -> None:
        # 实测：MDCx 有时把番号按两种写法各写一遍.
        self.assertEqual(
            clean_title("FC2-2021585 FC2-PPV-2021585 ★标题", "FC2-2021585"),
            "★标题",
        )


class LocatorTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _touch(self, relative: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<movie/>", encoding="utf-8")
        return path

    def _locator(self, **kwargs: object) -> NfoLocator:
        options: dict[str, object] = {
            "patterns": ["{stem}.nfo", "{number}.nfo"],
            "match_number_prefix": True,
            "unique_in_dir": True,
            "depth": 1,
        }
        options.update(kwargs)
        return NfoLocator(**options)  # type: ignore[arg-type]

    def test_same_stem_wins(self) -> None:
        video = self._touch("ABC-123.mp4")
        nfo = self._touch("ABC-123.nfo")
        self._touch("other.nfo")
        self.assertEqual(self._locator().find(str(video), "ABC-123"), nfo)

    def test_cd_file_falls_back_to_number(self) -> None:
        video = self._touch("ABC-123 CD1.mp4")
        nfo = self._touch("ABC-123.nfo")
        self.assertEqual(self._locator().find(str(video), "ABC-123"), nfo)

    def test_titled_nfo_matched_by_prefix(self) -> None:
        video = self._touch("ABC-123.mp4")
        nfo = self._touch("ABC-123 タイトル.nfo")
        self.assertEqual(self._locator().find(str(video), "ABC-123"), nfo)

    def test_lookalike_number_not_matched(self) -> None:
        video = self._touch("ABC-1234.mp4")
        self._touch("ABC-123.nfo")
        nfo = self._touch("ABC-1234.nfo")
        self.assertEqual(self._locator().find(str(video), "ABC-1234"), nfo)

    def test_root_search_depth_one(self) -> None:
        nfo = self._touch("ABC-123 タイトル/ABC-123.nfo")
        locator = self._locator(roots=[str(self.root)])
        self.assertEqual(locator.find(None, "ABC-123"), nfo)

    def test_index_matches_fc2_notation(self) -> None:
        # 目录名与文件名都是 fc2-ppv 写法, Amane 的番号是 FC2-xxx.
        nfo = self._touch("fc2-ppv 4861886-C/fc2-ppv 4861886-C.nfo")
        locator = self._locator(roots=[str(self.root)])
        self.assertEqual(locator.find(None, "FC2-4861886"), nfo)

    def test_index_does_not_match_other_number(self) -> None:
        self._touch("fc2-ppv 4861886-C/fc2-ppv 4861886-C.nfo")
        locator = self._locator(roots=[str(self.root)])
        self.assertIsNone(locator.find(None, "FC2-4861887"))

    def test_index_matches_multi_cd_stem(self) -> None:
        nfo = self._touch("fc2-ppv 4930958-C/fc2-ppv 4930958-C-cd1.nfo")
        locator = self._locator(roots=[str(self.root)])
        self.assertEqual(locator.find(None, "FC2-4930958"), nfo)

    def test_index_matches_titled_stem_with_ppv(self) -> None:
        nfo = self._touch("FC2-PPV-3123245 标题/FC2-PPV-3123245 标题.nfo")
        locator = self._locator(roots=[str(self.root)])
        self.assertEqual(locator.find(None, "FC2-3123245"), nfo)

    def test_index_prefers_shortest_stem(self) -> None:
        main = self._touch("abc/ABC-123.nfo")
        self._touch("abc/ABC-123 CD2.nfo")
        locator = self._locator(roots=[str(self.root)])
        self.assertEqual(locator.find(None, "ABC-123"), main)

    def test_root_without_depth(self) -> None:
        self._touch("ABC-123 タイトル/ABC-123.nfo")
        locator = self._locator(roots=[str(self.root)], depth=0)
        self.assertIsNone(locator.find(None, "ABC-123"))

    def test_allowed_roots_blocks_outside(self) -> None:
        video = self._touch("media/ABC-123.mp4")
        self._touch("media/ABC-123.nfo")
        locator = self._locator(allowed=[str(self.root / "elsewhere")])
        self.assertIsNone(locator.find(str(video), "ABC-123"))

    def test_allowed_roots_permits_inside(self) -> None:
        video = self._touch("media/ABC-123.mp4")
        nfo = self._touch("media/ABC-123.nfo")
        locator = self._locator(allowed=[str(self.root / "media")])
        self.assertEqual(locator.find(str(video), "ABC-123"), nfo)

    def test_missing_file_returns_none(self) -> None:
        self.assertIsNone(self._locator().find("/nonexistent/ABC-123.mp4", "ABC-123"))


class UrlHelperTest(unittest.TestCase):
    def test_http_only(self) -> None:
        self.assertEqual(http_url("https://a.test/x.jpg"), "https://a.test/x.jpg")
        self.assertEqual(http_url("//a.test/x.jpg"), "https://a.test/x.jpg")
        self.assertIsNone(http_url("poster.jpg"))
        self.assertIsNone(http_url(None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
