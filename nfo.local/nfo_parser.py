"""容错解析 MDCx / Kodi 风格 .nfo, 输出与 Amane ``MediaMetadata`` 对齐的字段.

本模块只依赖标准库, 不 import ``amane``: 既方便脱离主机做单元测试, 也避免插件
在 Amane 之外被导入时直接报错.

解析策略沿袭 MDCx ``mdcx/core/nfo.py::get_nfo_data``:

1. 先剥掉 ``<![CDATA[`` / ``]]>`` 字面量, 再交给容错解析器;
2. 用 HTML 语义 (而不是严格 XML) 解析, 因为真实 nfo 里存在未闭合标签、裸 ``&``;
3. 取不到 ``<title>`` 时不视为损坏 —— 只要还有别的字段就照常返回,
   由插件决定哪些字段能填.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Iterable, Sequence

#: HTML 空元素: 不入栈, 否则后面的兄弟节点会挂错父级.
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

#: 与文件名相位重叠的技术标记, 写进 Amane 会污染标签页 (这些信息由库内文件自己提供).
_TECHNICAL_TAGS = frozenset(
    {
        "1080p",
        "1080i",
        "720p",
        "480p",
        "2160p",
        "1440p",
        "4k",
        "4ks",
        "8k",
        "hd",
        "fhd",
        "uhd",
        "sd",
        "60fps",
        "hdr",
        "hdr10",
        "hevc",
        "hvc1",
        "hev1",
        "avc1",
        "avc",
        "x264",
        "x265",
        "h264",
        "h265",
        "avc",
        "bluray",
        "blu-ray",
        "webdl",
        "web-dl",
        "webrip",
        "dvdrip",
        "高清",
        "超清",
        "高分辨率",
        "高解析度",
        "高畫質",
        "蓝光",
        "藍光",
        "中文字幕",
        "中字",
        "字幕",
        "中文",
        "简中",
        "繁中",
        "内嵌字幕",
        "内封字幕",
        "外挂字幕",
        "有码",
        "有碼",
        "无码",
        "無碼",
        "無修正",
        "无修正",
        "破解",
        "无码破解",
        "流出",
        "里番",
        "裏番",
        "动漫",
        "動漫",
        "国产",
        "國產",
    }
)

#: 无信息量的占位标签 (抓取或翻译失败时写出).
_EMPTY_TAGS = frozenset({"无", "無", "无内容", "無內容", "其他", "其它"})

#: 「演员: 名字」这类由翻译功能回写的伪标签前缀.
_PSEUDO_TAG_PREFIXES = (
    "演员",
    "演員",
    "女优",
    "女優",
    "男优",
    "男優",
    "导演",
    "導演",
    "系列",
    "片商",
    "发行",
    "發行",
    "时长",
    "時長",
    "类别",
    "類別",
    "标签",
    "標籤",
)

_SPLIT_RE = re.compile(r"[,，、;；/\n]+")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_DATE_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
_TRANSLATION_NOTE_RE = re.compile(r"\n[ \t]*\n由[^\n]*提供翻译[ \t]*\n?$")
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")

_ACTOR_NO_NAME = frozenset(
    {
        "-",
        "n/a",
        "na",
        "none",
        "unknown",
        "未知",
        "未知演员",
        "未知演員",
        "不详",
        "不詳",
        "无",
        "無",
    }
)


class _Node:
    """最小的元素节点: 只记直接文本, 兄弟与子节点顺序保留."""

    __slots__ = ("tag", "attrs", "children", "text_parts")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[_Node] = []
        self.text_parts: list[str] = []

    @property
    def text(self) -> str:
        return "".join(self.text_parts)


class _TreeBuilder(HTMLParser):
    """把 nfo 建成一棵容忍错误的树."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root")
        self._stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "br":
            # 换行写进父节点的文本流, 与 MDCx 把 <br> 还原成 \n 的口径一致.
            self._stack[-1].text_parts.append("\n")
            return
        node = _Node(tag, {key: value or "" for key, value in attrs})
        self._stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "br":
            self._stack[-1].text_parts.append("\n")
            return
        self._stack[-1].children.append(_Node(tag, {key: value or "" for key, value in attrs}))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID_TAGS:
            return
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return
        # 没有对应开始标签的结束标签 (真实 nfo 常见): 忽略.

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].text_parts.append(data)

    def set_cdata_mode(self, *args: object, **kwargs: object) -> None:
        """刻意不进入 RCDATA / RAWTEXT 模式.

        ``html.parser`` 把 ``<title>`` / ``<textarea>`` 当 RCDATA, 于是未闭合的 ``<title>``
        会把整份 nfo 吞成一段文本, 后面的 plot / tag 全部丢失. nfo 里不会出现 script/style,
        整体关掉更划算: MDCx 写盘时已把 ``<`` ``&`` 转义, 文本里的 ``<`` 不会是标签.

        参数写成 ``*args, **kwargs``: 不同 Python 版本的 ``escapable`` 位置不同, 这里不关心.
        """


def _walk(node: _Node) -> Iterable[_Node]:
    for child in node.children:
        yield child
        yield from _walk(child)


def _find_all(root: _Node, tag: str) -> list[_Node]:
    return [node for node in _walk(root) if node.tag == tag]


def _deep_text(node: _Node) -> str:
    """节点及其后代的全部文本; 直接文本为空时用来兜底."""
    parts = [node.text]
    for child in node.children:
        parts.append(_deep_text(child))
    return "".join(parts)


def _node_text(node: _Node) -> str:
    direct = node.text
    return direct if direct.strip() else _deep_text(node)


def _first_text(root: _Node, *tags: str) -> str:
    """按给定标签顺序取第一个非空文本 (对应 MDCx 的逐级回退)."""
    for tag in tags:
        for node in _find_all(root, tag):
            value = _node_text(node).strip()
            if value:
                return value
    return ""


def _series(root: _Node, actor_names: Sequence[str]) -> str:
    """系列优先取 ``<series>``; 退回 ``<set>`` 时排除与演员同名的那一项.

    MDCx 会把「合集」写成 ``<set>``, 有些片商会把演员也写成一个 set —— 直接用第一个 set
    会把演员名当系列.
    """
    value = _first_text(root, "series").strip()
    if value:
        return value
    actors = {name.strip().casefold() for name in actor_names if name.strip()}
    for node in _find_all(root, "set"):
        names = [child for child in node.children if child.tag == "name"]
        text = (_node_text(names[0]).strip() if names else node.text.strip())
        if text and text.casefold() not in actors:
            return text
    return ""


def _all_texts(root: _Node, tag: str) -> list[str]:
    out: list[str] = []
    for node in _find_all(root, tag):
        value = _node_text(node).strip()
        if value:
            out.append(value)
    return out


def decode_nfo(raw: bytes, encodings: Sequence[str]) -> str | None:
    """按给定编码依次尝试解码; 全部失败返回 ``None``.

    ``utf-8-sig`` 与 ``utf-8`` 都会自动去掉 BOM, 因此统一用 ``utf-8-sig`` 打头.
    """
    tried: set[str] = set()
    for encoding in encodings:
        name = encoding.strip().lower()
        if not name or name in tried:
            continue
        tried.add(name)
        try:
            return raw.decode(name)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def _clean_plot(text: str, original_plot: str) -> str:
    """还原 MDCx 写出时的换行, 去掉翻译注记与重复的原文段落."""
    value = text.replace("\r\n", "\n").replace("\r", "\n")
    # 少数 nfo 把 <br> 当普通文本写入 (或 CDATA 内被转义), 这里再兜一次.
    value = _BR_RE.sub("\n", value)
    value = value.replace("\u00a0", " ")
    if original_plot:
        value = value.replace(original_plot, "")
    value = _TRANSLATION_NOTE_RE.sub("", value)
    value = re.sub(r"\n[ \t]*\n", "\n\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _truncate_plot(value: str, limit: int) -> str:
    """按段落边界截断超长剧情 (FC2 的 nfo 常把活动说明与版权声明一起写进 plot)."""
    if limit <= 0 or len(value) <= limit:
        return value
    head = value[:limit]
    cut = head.rfind("\n\n")
    if cut < limit // 2:
        cut = max(head.rfind("。"), head.rfind(". "), head.rfind("\n"))
    if cut > limit // 3:
        head = head[:cut]
    return head.rstrip(" \n。.") + "…"


def _normalize_date(value: str) -> str | None:
    match = _DATE_RE.search(value)
    if match is None:
        return None
    year, month, day = match.groups()
    month_i, day_i = int(month), int(day)
    if not (1 <= month_i <= 12 and 1 <= day_i <= 31):
        return None
    return f"{year}-{month_i:02d}-{day_i:02d}"


def _normalize_runtime(value: str) -> int | None:
    text = value.strip()
    clock = _CLOCK_RE.match(text)
    if clock is not None:
        hours, minutes, seconds = clock.groups()
        total = int(hours) * 60 + int(minutes)
        if seconds is not None and int(seconds) >= 30:
            total += 1
        return total or None
    digits = re.search(r"\d+", text)
    if digits is None:
        return None
    number = int(digits.group())
    if number <= 0:
        return None
    # 少数抓取器把秒写进 runtime; 超过 1000 分钟按秒换算.
    if number >= 1000:
        number = round(number / 60)
    return number or None


def _normalize_score(value: str) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", value.replace(",", "."))
    if match is None:
        return None
    score = float(match.group())
    if score > 10:
        score = score / 10
    if score <= 0 or score > 10:
        return None
    return round(score, 1)


@dataclass(slots=True)
class NfoData:
    """一份 nfo 的解析结果; 所有字段都已去掉空白, 缺省为 ``None`` / 空列表."""

    title: str | None = None
    original_title: str | None = None
    number: str | None = None
    plot: str | None = None
    original_plot: str | None = None
    actors: list[str] = field(default_factory=list)
    directors: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    release: str | None = None
    runtime: int | None = None
    score: float | None = None
    studio: str | None = None
    publisher: str | None = None
    series: str | None = None
    poster: str | None = None
    thumb: str | None = None
    trailer: str | None = None
    external_ids: dict[str, str] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not any(
            (
                self.title,
                self.number,
                self.plot,
                self.actors,
                self.tags,
                self.release,
                self.studio,
                self.publisher,
                self.series,
            )
        )


def _dedupe(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out


def _split_tags(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        for piece in _SPLIT_RE.split(value):
            piece = piece.strip().strip("\u3000")
            if piece:
                out.append(piece)
    return out


def _is_technical_tag(tag: str) -> bool:
    normalized = re.sub(r"[\s_]+", "", tag).casefold()
    return normalized in _TECHNICAL_TAGS


def _is_pseudo_tag(tag: str, actor_names: set[str], number: str | None) -> bool:
    if ":" in tag or "：" in tag:
        return True
    stripped = tag.strip()
    if stripped.casefold() in actor_names:
        return True
    for prefix in _PSEUDO_TAG_PREFIXES:
        if stripped.startswith(prefix) and len(stripped) > len(prefix):
            return True
    return number is not None and stripped.casefold() == number.casefold()


def clean_tags(
    raw_tags: Iterable[str],
    *,
    actor_names: Iterable[str] = (),
    number: str | None = None,
    extra_filter: Iterable[str] = (),
    drop_technical: bool = True,
    drop_number_prefix: bool = True,
) -> list[str]:
    """把 nfo 的 tag 洗成可以进 Amane 标签体系的形态.

    Amane 的 ``tags`` 是分类实体 (参与 facet 合并与筛选), 所以文件名相位
    (分辨率 / 中字 / 马赛克) 与翻译回写的伪标签必须去掉, 否则标签页会被污染.
    """
    actors = {name.strip().casefold() for name in actor_names if name.strip()}
    extra = {word.strip().casefold() for word in extra_filter if word.strip()}
    prefix = ""
    if drop_number_prefix and number:
        # 「FC2」这种与番号首段同名的标签只是把片商/系列再写一遍, 没有信息量.
        # 首段可能带数字 (FC2 / H4610 / 300MIUM), 所以字母后面允许跟数字.
        match = re.match(r"[A-Za-z]+[0-9]*", number.strip())
        if match is not None and len(match.group()) >= 2:
            prefix = match.group().casefold()
    kept: list[str] = []
    for tag in _split_tags(raw_tags):
        if drop_technical and _is_technical_tag(tag):
            continue
        if tag.strip() in _EMPTY_TAGS:
            continue
        if prefix and tag.casefold() == prefix:
            continue
        if extra and tag.casefold() in extra:
            continue
        if _is_pseudo_tag(tag, actors, number):
            continue
        kept.append(tag)
    return _dedupe(kept)


def parse_nfo(
    content: str,
    *,
    drop_technical_tags: bool = True,
    extra_tag_filter: Sequence[str] = (),
    plot_max_chars: int = 0,
    drop_number_prefix_tags: bool = True,
) -> NfoData | None:
    """解析 nfo 正文; 完全取不到内容时返回 ``None``."""
    if not content.strip():
        return None
    text = content.lstrip("\ufeff").replace("<![CDATA[", "").replace("]]>", "")
    builder = _TreeBuilder()
    try:
        builder.feed(text)
        builder.close()
    except Exception:  # noqa: BLE001 - 解析器的容错兜底: 已喂进去的部分仍然可用
        pass
    root = builder.root

    title = _first_text(root, "title") or None
    number = _first_text(root, "num") or None
    original_title = _first_text(root, "originaltitle") or None

    original_plot = _first_text(root, "originalplot")
    raw_plot = _first_text(root, "plot") or _first_text(root, "outline")
    plot = _truncate_plot(_clean_plot(raw_plot, original_plot), plot_max_chars) if raw_plot else ""

    actor_names: list[str] = []
    for actor in _find_all(root, "actor"):
        names = [node for node in actor.children if node.tag == "name"]
        # 有 <name> 子节点时只认它, 否则取 actor 的直接文本: 深度兜底会把 <type>Actor</type> 拼进来.
        value = _node_text(names[0]).strip() if names else actor.text.strip()
        if value and value.casefold() not in _ACTOR_NO_NAME:
            actor_names.append(value)
    actor_names = _dedupe(actor_names)

    directors = _dedupe(
        piece
        for value in _all_texts(root, "director")
        for piece in _SPLIT_RE.split(value)
        if piece.strip()
    )

    raw_tags = _all_texts(root, "tag")
    if not raw_tags:
        raw_tags = _all_texts(root, "genre")
    tags = clean_tags(
        raw_tags,
        actor_names=actor_names,
        number=number,
        extra_filter=extra_tag_filter,
        drop_technical=drop_technical_tags,
        drop_number_prefix=drop_number_prefix_tags,
    )

    release_raw = _first_text(root, "release", "releasedate", "premiered")
    release = _normalize_date(release_raw) if release_raw else None

    runtime_raw = _first_text(root, "runtime")
    runtime = _normalize_runtime(runtime_raw) if runtime_raw else None
    rating_raw = _first_text(root, "rating")
    score = _normalize_score(rating_raw) if rating_raw else None

    external_ids: dict[str, str] = {}
    for node in _walk(root):
        if node.tag.endswith("id") and len(node.tag) > 2:
            value = _node_text(node).strip()
            if value:
                external_ids.setdefault(node.tag, value)

    data = NfoData(
        title=title,
        original_title=original_title,
        number=number,
        plot=plot or None,
        original_plot=original_plot or None,
        actors=actor_names,
        directors=directors,
        tags=tags,
        release=release,
        runtime=runtime,
        score=score,
        studio=_first_text(root, "studio", "maker") or None,
        publisher=_first_text(root, "publisher", "label") or None,
        series=_series(root, actor_names) or None,
        poster=_first_text(root, "poster") or None,
        thumb=_first_text(root, "cover", "thumb") or None,
        trailer=_first_text(root, "trailer") or None,
        external_ids=external_ids,
    )
    return None if data.empty else data
