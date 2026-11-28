"""同目录字幕的发现、匹配与格式转换.

主机只接受 WebVTT 正文, 也不读本机字幕文件, 因此 srt / ass / ssa 都由这里转换.

匹配规则 (按优先级):
1. 字幕文件名与视频文件名完全相同 (``PRED-870.srt``);
2. 视频名 + 分隔符 + 语言标签 (``PRED-870.chs.srt`` / ``PRED-870.zh-CN.forced.srt``);
3. 同目录内不与任何视频同名的"孤儿"字幕 (``subs.srt`` / ``字幕.srt``).

第 3 条是给匹配失败准备的兜底: 与其什么都不给, 不如都列出来让用户在播放器的字幕
菜单里自己选. 反过来, 属于同目录另一个视频的字幕不会被列进来 —— 分集目录里
``cd1.chs.srt`` 不会挂到 ``cd2`` 上.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

#: 可直接读取的字幕扩展名, 按可交付质量排序 (vtt 原样, srt/ass 需转换).
SUBTITLE_SUFFIXES: tuple[str, ...] = (".vtt", ".srt", ".ass", ".ssa")

#: 额外查找的子目录. 空串表示视频所在目录本身.
SEARCH_DIRS: tuple[str, ...] = ("", "Subs", "subs", "Sub", "sub", "字幕", "Subtitles", "subtitles")

#: 视频扩展名, 用于判断一条字幕是否属于同目录的另一个视频.
VIDEO_SUFFIXES: frozenset[str] = frozenset(
    {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".wmv", ".flv", ".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".strm"}
)

#: 语言标签 -> 展示名 / BCP-47. 大小写不敏感, 取最长匹配.
_LANGUAGES: dict[str, tuple[str, str | None]] = {
    "chs": ("简体中文", "zh-CN"),
    "sc": ("简体中文", "zh-CN"),
    "zh-cn": ("简体中文", "zh-CN"),
    "zh_cn": ("简体中文", "zh-CN"),
    "cn": ("简体中文", "zh-CN"),
    "简体": ("简体中文", "zh-CN"),
    "简中": ("简体中文", "zh-CN"),
    "简体中文": ("简体中文", "zh-CN"),
    "cht": ("繁體中文", "zh-TW"),
    "tc": ("繁體中文", "zh-TW"),
    "zh-tw": ("繁體中文", "zh-TW"),
    "zh_tw": ("繁體中文", "zh-TW"),
    "tw": ("繁體中文", "zh-TW"),
    "hk": ("繁體中文", "zh-HK"),
    "繁体": ("繁體中文", "zh-TW"),
    "繁中": ("繁體中文", "zh-TW"),
    "繁體中文": ("繁體中文", "zh-TW"),
    "zh": ("中文", "zh"),
    "chi": ("中文", "zh"),
    "zho": ("中文", "zh"),
    "中文": ("中文", "zh"),
    "中字": ("中文", "zh"),
    "中文字幕": ("中文", "zh"),
    "en": ("English", "en"),
    "eng": ("English", "en"),
    "english": ("English", "en"),
    "英文": ("English", "en"),
    "ja": ("日本語", "ja"),
    "jp": ("日本語", "ja"),
    "jpn": ("日本語", "ja"),
    "japanese": ("日本語", "ja"),
    "日文": ("日本語", "ja"),
    "ko": ("한국어", "ko"),
    "kor": ("한국어", "ko"),
    "bilingual": ("双语", None),
    "双语": ("双语", None),
    "中英": ("双语", None),
    "双字": ("双语", None),
    "forced": ("强制", None),
    "sdh": ("听障", None),
}

#: 视为语言标签分隔符的字符: 标签里不带这些, 因此可以安全地按它们切分.
_SEPARATORS = "._-— []()（）【】"

_TIMESTAMP_ASS = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})\s*$")
_BRACE_BLOCK = re.compile(r"\{[^{}]*\}")

#: WebVTT 允许的行内标签. 其余 (多见于 SRT 里的 ``<font color=...>``) 一律剥掉只留文本,
#: 否则浏览器会把标签当普通文字显示出来.
_ALLOWED_VTT_TAGS = frozenset({"b", "i", "u", "c", "v", "lang", "ruby", "rt"})
_TAG = re.compile(r"<\s*/?\s*([a-zA-Z]+)(?:[^<>]*)>")


def _clean_markup(text: str) -> str:
    def strip_tag(match: re.Match[str]) -> str:
        return match.group(0) if match.group(1).casefold() in _ALLOWED_VTT_TAGS else ""

    return _TAG.sub(strip_tag, text)


@dataclass(frozen=True, slots=True)
class SubtitleFile:
    """一条可交付的字幕: 文件路径 + 展示名 + 语言 + 匹配得分."""

    path: Path
    label: str
    language: str | None
    #: 越小越优先: 完全同名 (0) < 带语言标签 (1) < 孤儿 (2).
    tier: int
    order: int


def decode_text(raw: bytes) -> str:
    """按常见编码依次尝试.

    BOM 优先判定: 少数文件是 UTF-16 却挂着 ``.ass`` 扩展名, 若先试 utf-8 之外的猜测编码,
    gb18030 可能把 UTF-16 的字节流"成功"解成乱码, 后续就再也看不出它是字幕了.
    """
    if not raw:
        return ""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for encoding in ("utf-8", "gb18030", "big5"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _detect_format(text: str, suffix: str) -> str:
    """按内容判断字幕格式, 扩展名只作兜底.

    实际库里存在把 SRT 存成 ``.ass`` 的文件 (甚至是 UTF-16), 只按扩展名分发会转出空字幕.
    """
    head = text.lstrip("\ufeff \t\r\n")[:64].upper()
    if head.startswith("WEBVTT"):
        return "vtt"
    if "[EVENTS]" in text[:20000].upper() or re.search(r"^[ \t]*Dialogue[ \t]*:", text, re.IGNORECASE | re.MULTILINE):
        return "ass"
    if "-->" in text:
        return "srt"
    return "ass" if suffix in {".ass", ".ssa"} else "srt"



def _language_of(stem_rest: str) -> tuple[str, str | None] | None:
    """从 "chs" / "zh-CN" / "zh.CN.forced" 这类尾缀里取语言.

    先把整段当成一个标签查 ("zh-CN" 不该被拆成 zh + CN), 查不到再逐片段查;
    有任何片段认不出来就判定为"不是语言标签", 从而不参与匹配.
    """
    tokens = [token for token in re.split(f"[{re.escape(_SEPARATORS)}]+", stem_rest.casefold()) if token]
    if not tokens:
        return None
    entry = _LANGUAGES.get("-".join(tokens))
    if entry is not None:
        return entry
    if any(token not in _LANGUAGES for token in tokens):
        return None
    return _LANGUAGES[tokens[0]]



def _tier_for(video_stem: str, sub_stem: str) -> tuple[int, str, str | None] | None:
    """判断这条字幕是否属于该视频; 返回 (tier, 展示语言名, BCP-47)."""
    video_key = video_stem.casefold()
    sub_key = sub_stem.casefold()
    if sub_key == video_key:
        return 0, "", None
    if not sub_key.startswith(video_key) or sub_key[len(video_key)] not in _SEPARATORS:
        return None
    parsed = _language_of(sub_key[len(video_key) :])
    if parsed is None:
        return None
    return 1, parsed[0], parsed[1]


def _label(sub: Path, language_name: str) -> str:
    if language_name:
        return f"{language_name} · {sub.name}"
    return sub.name


def _suffix_rank(path: Path) -> int:
    try:
        return SUBTITLE_SUFFIXES.index(path.suffix.casefold())
    except ValueError:
        return len(SUBTITLE_SUFFIXES)


#: 额外查找的子目录名 (大小写敏感, 按实际目录名匹配).
_EXTRA_DIR_NAMES: frozenset[str] = frozenset(SEARCH_DIRS[1:])

#: discover 结果的有效期: 探测与取字幕会在几十秒内重复问同一个视频.
_CACHE_TTL_SECONDS = 20.0
_CACHE_MAX_ENTRIES = 256
_cache: dict[str, tuple[float, tuple["SubtitleFile", ...]]] = {}


def _subtitle_entries(directory: Path) -> list[Path]:
    """一层目录里的字幕文件. 用 os.scandir: 条目自带 stat 缓存, 网盘挂载下少一轮往返."""
    found: list[Path] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if Path(entry.name).suffix.casefold() not in SUBTITLE_SUFFIXES:
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                found.append(Path(entry.path))
    except OSError:
        return []
    return found


def _discover_uncached(video: Path) -> tuple[SubtitleFile, ...]:
    try:
        with os.scandir(video.parent) as entries:
            listing = list(entries)
    except OSError:
        return ()

    # 同目录里其它视频的名字, 用于排除"属于另一集的字幕"; 顺带挑出字幕子目录.
    other_stems: set[str] = set()
    sub_paths: list[Path] = []
    extra_dirs: list[Path] = []
    for entry in listing:
        try:
            if entry.is_dir():
                if entry.name in _EXTRA_DIR_NAMES:
                    extra_dirs.append(Path(entry.path))
                continue
            if not entry.is_file():
                continue
        except OSError:
            continue
        suffix = Path(entry.name).suffix.casefold()
        if suffix in SUBTITLE_SUFFIXES:
            try:
                # 0 字节字幕 (下载中断留下的占位文件) 会顶掉同语言的正常字幕, 直接跳过.
                if entry.stat().st_size > 0:
                    sub_paths.append(Path(entry.path))
            except OSError:
                continue
        elif suffix in VIDEO_SUFFIXES:
            stem = Path(entry.name).stem.casefold()
            if stem != video.stem.casefold():
                other_stems.add(stem)
    for directory in extra_dirs:
        sub_paths.extend(_subtitle_entries(directory))

    matched: list[SubtitleFile] = []
    orphans: list[SubtitleFile] = []
    for sub in sub_paths:
        tier = _tier_for(video.stem, sub.stem)
        if tier is None:
            if any(sub.stem.casefold().startswith(stem) for stem in other_stems):
                continue
            orphans.append(
                SubtitleFile(path=sub, label=sub.name, language=None, tier=2, order=_suffix_rank(sub))
            )
            continue
        rank, language_name, language = tier
        matched.append(
            SubtitleFile(
                path=sub,
                label=_label(sub, language_name),
                language=language,
                tier=rank,
                order=_suffix_rank(sub),
            )
        )

    # 同名不同格式不合并. 实际库里 ``xxx.chs.srt`` 与 ``xxx.chs.ass`` 常常是两种语言的内容,
    # 合并会让用户在字幕菜单里失去选择; 同一份字幕导出两种格式时多出一个条目也无妨.
    ordered = sorted(matched, key=lambda it: (it.tier, it.order, it.path.name.casefold()))
    ordered.extend(sorted(orphans, key=lambda it: (it.order, it.path.name.casefold())))
    return tuple(ordered)


def discover(video: Path) -> tuple[SubtitleFile, ...]:
    """找出该视频可用的全部字幕, 按可用性排序. 阻塞调用, 需在线程池里执行."""
    key = str(video)
    now = time.monotonic()
    hit = _cache.get(key)
    if hit is not None and hit[0] > now:
        return hit[1]
    result = _discover_uncached(video)
    if len(_cache) >= _CACHE_MAX_ENTRIES:
        _cache.clear()
    _cache[key] = (now + _CACHE_TTL_SECONDS, result)
    return result



def _ass_time(value: str) -> str | None:
    match = _TIMESTAMP_ASS.match(value)
    if match is None:
        return None
    hours, minutes, seconds, fraction = match.groups()
    millis = fraction.ljust(3, "0")[:3]
    return f"{int(hours):02d}:{int(minutes):02d}:{int(seconds):02d}.{millis}"


def _clean_ass_text(text: str) -> str:
    """去掉覆盖标签块, 把 ASS 换行与硬空格还原成字幕文本."""
    text = _BRACE_BLOCK.sub("", text)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return _clean_markup(text).strip()


def ass_to_vtt(text: str) -> str:
    """把 ASS/SSA 的对话行转成 WebVTT: 只保留时间与文本, 样式一律丢弃."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[str] = []
    in_events = False
    columns: list[str] | None = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.casefold() == "[events]"
            continue
        if not in_events:
            continue
        if stripped.casefold().startswith("format:"):
            columns = [part.strip().casefold() for part in stripped.split(":", 1)[1].split(",")]
            continue
        if not stripped.casefold().startswith("dialogue:"):
            continue
        if columns is None:
            columns = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
        body = stripped.split(":", 1)[1]
        parts = body.split(",", len(columns) - 1)
        if len(parts) < len(columns):
            continue
        row = dict(zip(columns, parts, strict=False))
        start = _ass_time(row.get("start", ""))
        end = _ass_time(row.get("end", ""))
        content = _clean_ass_text(row.get("text", ""))
        if start is None or end is None or not content:
            continue
        cues.append(f"{start} --> {end}\n{content}")
    return "WEBVTT\n\n" + "\n\n".join(cues) + "\n"


def srt_to_vtt(text: str) -> str:
    """SRT -> WebVTT: 时间戳逗号换成点, 去掉 ASS 残留的内联标签, 保留序号作为 cue id."""
    body = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    out: list[str] = []
    for line in body.split("\n"):
        stripped = line.strip()
        if "-->" in stripped:
            before, _, after = stripped.partition("-->")
            out.append(f"{before.strip().replace(',', '.')} --> {after.strip().replace(',', '.')}")
            continue
        out.append(_clean_markup(_BRACE_BLOCK.sub("", line)))
    return "WEBVTT\n\n" + "\n".join(out).strip() + "\n"


def to_vtt(path: Path) -> str:
    """读取并转换成 WebVTT 正文. 阻塞调用, 需在线程池里执行."""
    raw = path.read_bytes()
    text = decode_text(raw)
    suffix = path.suffix.casefold()
    kind = _detect_format(text, suffix)
    if kind == "vtt":
        if text.lstrip("\ufeff").lstrip().upper().startswith("WEBVTT"):
            return text.lstrip("\ufeff")
        return "WEBVTT\n\n" + text.strip() + "\n"
    if kind == "ass":
        converted = ass_to_vtt(text)
        # 认错了格式会得到空字幕, 这时按 SRT 再试一次, 免得用户在菜单里选到一条空轨道.
        if "-->" in converted:
            return converted
        return srt_to_vtt(text)
    return srt_to_vtt(text)
