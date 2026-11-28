"""nfo 文件的定位与字符串清洗 (纯标准库).

拆出来是为了能脱离 Amane 与 pydantic 单独测试: 查找规则一旦出错, 表现是「刮削时
本源永远没命中」, 很难从任务日志里看出来.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

_LOG = logging.getLogger("amane.plugin.nfo_local")

NFO_SUFFIX = ".nfo"
#: 番号之后允许紧跟的分隔符; 用来避免 ABC-123 命中 ABC-1234.
SEPARATORS = frozenset(" -_.[(（【")
#: 剥掉番号后可以继续吃掉的字符. 不含括号: 标题常以「【傑作！】」开头, 吃掉就成了残句.
_TRIM_AFTER_NUMBER = " -_."


def http_url(value: str | None) -> str | None:
    """只放行真正可下载的地址; 本地相对路径一律丢弃 (Amane 的资源库只认 http/https)."""
    if not value:
        return None
    url = value.strip()
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith(("http://", "https://")):
        return url
    return None


def id_from_url(url: str) -> str | None:
    """从详情页地址里取标识: ``https://javdb.com/v/AbCd`` -> ``AbCd``."""
    path = urlsplit(url).path.rstrip("/")
    segment = path.rsplit("/", 1)[-1] if path else ""
    return segment or None


_ALNUM_RE = re.compile(r"[^0-9A-Z]+")
_DIGIT_RUN_RE = re.compile(r"\d{3,}")
_ASCII_PREFIX_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z\-_. ]*$")


def number_key(value: str) -> str:
    """番号的书写归一: ``fc2-ppv 4861886`` / ``FC2PPV-4861886`` / ``FC2-4861886`` 视作同一个.

    MDCx 写出的 ``<num>`` 与 Amane 解析文件名得到的番号常常是不同写法, 直接字符串比较会漏判.
    """
    key = _ALNUM_RE.sub("", (value or "").upper())
    return key.replace("FC2PPV", "FC2")


_ASCII_ONLY_RE = re.compile(r"[0-9A-Za-z\-_. ]+")


def is_number_like(text: str, number: str) -> bool:
    """判断一段文本是不是「只有番号」.

    这批 nfo 里 ``<title>`` 往往就是番号本身 (站点标题没抓到), 直接拿来当标题会顶掉在线来源的
    正常标题, 所以必须先认出来跳过. 含中日文的文本一定不是番号 —— 番号只由 ASCII 组成.
    """
    value = (text or "").strip()
    if not value or _ASCII_ONLY_RE.fullmatch(value) is None:
        return False
    target = number_key(number)
    if not target:
        return False
    if number_key(value) == target:
        return True
    # 番号后面可能挂着 C / CH / CD1 这类后缀
    rest = strip_number_prefix(value, number)
    return not rest or (len(rest) <= 3 and _ASCII_ONLY_RE.fullmatch(rest) is not None)


def strip_number_prefix(title: str, number: str) -> str:
    """去掉标题前的番号与末尾分集号; 整条标题就是番号时返回空串."""
    original = title.strip()
    value = original
    target = (number or "").strip()

    if target and value.casefold().startswith(target.casefold()):
        rest = value[len(target) :]
        if not rest:
            return ""
        if rest[0] in SEPARATORS:
            value = rest.lstrip(_TRIM_AFTER_NUMBER)
    else:
        # 写法不一致时 (fc2-ppv 4861886 vs FC2PPV-4861886) 用数字串定位前缀.
        # 前缀只允许 ASCII: 已进入标题正文的日文/中文标题不会误伤.
        match = _DIGIT_RUN_RE.search(target)
        if match is not None:
            digits = match.group()
            index = value.find(digits)
            if 0 <= index <= 12:
                prefix = value[:index]
                if not prefix or _ASCII_PREFIX_RE.fullmatch(prefix):
                    rest = value[index + len(digits) :]
                    value = re.sub(r"^[\s\-_.]+(?:(?:C|CH|CD\d?)(?![A-Za-z]))?[\s\-_.]*", "", rest, flags=re.IGNORECASE)

    value = strip_cd_suffix(value)
    return value.strip(" \u3000")


def strip_cd_suffix(title: str) -> str:
    """去掉末尾的 ``CD1`` / `` 1`` 分集号, 与 MDCx 读 nfo 时的处理一致."""
    return re.sub(r"[ _](?:CD)?\d$", "", title, flags=re.IGNORECASE).strip(" \u3000")


#: MDCx 会把这些站点名拼在 originaltitle 末尾, 进 Amane 的标题不需要.
_SITE_SUFFIX_RE = re.compile(
    r"\s*[|｜]\s*(?:FC2電子市場|FC2电子市场|FANZA|DUGA|JavDB|JavBus)\s*$",
    re.IGNORECASE,
)


def clean_title(raw: str, number: str) -> str:
    """把 nfo 的标题洗成可以入库的形态: 去站点尾注、去番号前缀、去分集后缀.

    番号可能以不同写法重复出现在开头 (``FC2-2021585 FC2-PPV-2021585 标题``), 所以循环剥.
    """
    value = _SITE_SUFFIX_RE.sub("", (raw or "").strip())
    for _ in range(3):
        stripped = strip_number_prefix(value, number)
        if stripped == value:
            break
        value = stripped
        if not value:
            return ""
    return value.strip(" -_|｜\u3000")


def pick_by_number(entries: dict[str, Path], number: str) -> Path | None:
    """在目录列表 (键已 casefold) 里按番号挑 nfo; 多个候选时取文件名最短的."""
    target = number.strip().casefold()
    if not target:
        return None
    best: tuple[int, Path] | None = None
    for name, path in entries.items():
        if not name.endswith(NFO_SUFFIX):
            continue
        stem = name[: -len(NFO_SUFFIX)]
        if stem == target:
            return path
        if not stem.startswith(target):
            continue
        tail = stem[len(target) :]
        if not tail or tail[0] not in SEPARATORS:
            continue
        if best is None or len(stem) < best[0]:
            best = (len(stem), path)
    return best[1] if best is not None else None


def number_pattern(number: str) -> re.Pattern[str] | None:
    """把番号编译成锚定正则, 允许写法与后缀差异.

    ``FC2-4861886`` 应命中 ``fc2-ppv 4861886-C.nfo`` / ``fc2-ppv 4861886-C-cd1.nfo`` /
    ``FC2PPV-4861886.nfo``; ``ABC-123`` 不应命中 ``ABC-1234.nfo`` —— 所以数字后面用
    负向断言挡住「再跟一位数字」的情况.
    """
    tokens = [part for part in re.split(r"[^0-9A-Za-z]+", (number or "").upper()) if part]
    if not tokens:
        return None
    parts: list[str] = []
    for pos, token in enumerate(tokens):
        parts.append(re.escape(token))
        if pos == len(tokens) - 1:
            break
        # FC2 家族: fc2-ppv / fc2ppv / fc2 ppv 等价.
        parts.append(r"[\s\-_.]*(?:PPV)?[\s\-_.]*" if token == "FC2" else r"[\s\-_.]*")
    return re.compile("^" + "".join(parts) + r"(?![0-9A-Za-z])", re.IGNORECASE)


def pick_from_index(index: dict[str, Path], number: str) -> Path | None:
    """在号索引 (键为文件名小写) 里按番号取 nfo.

    索引里同时有 ``fc2-ppv 4861886-C.nfo``、``FC2-PPV-3123245 标题.nfo`` 这类写法,
    所以用 :func:`number_pattern` 做锚定匹配, 而不是字符串前缀比较.
    """
    target = (number or "").strip().casefold()
    if not target:
        return None
    direct = index.get(target)
    if direct is not None:
        return direct
    pattern = number_pattern(number)
    if pattern is None:
        return None
    best: tuple[int, Path] | None = None
    for stem, path in index.items():
        if pattern.match(stem) is None:
            continue
        # 同一番号可能有多个分集, 取文件名最短的那个 (通常是主文件).
        if best is None or len(stem) < best[0]:
            best = (len(stem), path)
    return best[1] if best is not None else None


class NfoLocator:
    """按一次刮削的上下文查找 nfo; 目录只列一次, 由调用方放入线程池执行.

    查找顺序:

    1. 与视频同名的 ``.nfo``;
    2. ``nfo_name_patterns`` 里的模板, 按顺序;
    3. 同目录下以番号开头的 nfo;
    4. 同目录唯一 nfo;
    5. ``lookup_roots`` 下的号索引.
    """

    def __init__(
        self,
        *,
        patterns: list[str],
        roots: list[str] | None = None,
        allowed: list[str] | None = None,
        depth: int = 1,
        max_dirs: int = 20000,
        match_number_prefix: bool = True,
        unique_in_dir: bool = True,
        index_provider: Callable[[Path, NfoLocator], dict[str, Path]] | None = None,
    ) -> None:
        self._patterns = patterns
        self._roots = [Path(item).expanduser() for item in (roots or [])]
        self._allowed = [Path(item).expanduser() for item in (allowed or [])]
        self._depth = max(0, depth)
        self._budget = max(1, max_dirs)
        self._match_prefix = match_number_prefix
        self._unique_in_dir = unique_in_dir
        # 宿主可以给一个带缓存/过期的索引实现; 不给就每次现扫.
        self._index_provider = index_provider
        self._files: dict[Path, dict[str, Path]] = {}
        self._dirs: dict[Path, list[Path]] = {}

    def find(self, file_path: str | None, number: str) -> Path | None:
        found: Path | None = None
        if file_path:
            found = self._beside(Path(file_path), number)
        if found is None:
            for root in self._roots:
                found = pick_from_index(self._index_for(root), number)
                if found is not None:
                    break
        if found is None:
            return None
        if self._allowed and not self._is_allowed(found):
            _LOG.warning("nfo outside allowed_roots skipped: %s", found)
            return None
        return found

    def build_index(self, root: Path) -> dict[str, Path]:
        """把根目录 (含 ``depth`` 层子目录) 里的 nfo 建成 ``{文件名小写: 路径}`` 索引."""
        index: dict[str, Path] = {}
        level: list[Path] = [root]
        for depth in range(self._depth + 1):
            next_level: list[Path] = []
            for directory in level:
                for name, path in self._files_in(directory).items():
                    if name.endswith(NFO_SUFFIX):
                        index.setdefault(name[: -len(NFO_SUFFIX)], path)
                if depth < self._depth:
                    next_level.extend(self._subdirs(directory))
            level = next_level
            if not level:
                break
        return index

    def _index_for(self, root: Path) -> dict[str, Path]:
        if self._index_provider is not None:
            return self._index_provider(root, self)
        return self.build_index(root)

    # ---- 内部 ----

    def _beside(self, video: Path, number: str) -> Path | None:
        entries = self._files_in(video.parent)
        same_stem = f"{video.stem}{NFO_SUFFIX}".casefold()
        if same_stem in entries:
            return entries[same_stem]
        for pattern in self._patterns:
            try:
                name = pattern.format(stem=video.stem, number=number)
            except (KeyError, IndexError, ValueError):
                continue
            hit = entries.get(f"{name}{NFO_SUFFIX}".casefold()) or entries.get(name.casefold())
            if hit is not None:
                return hit
        if self._match_prefix:
            hit = pick_by_number(entries, number)
            if hit is not None:
                return hit
        if self._unique_in_dir:
            nfos = [path for name, path in entries.items() if name.endswith(NFO_SUFFIX)]
            if len(nfos) == 1:
                return nfos[0]
        return None

    def _files_in(self, directory: Path) -> dict[str, Path]:
        cached = self._files.get(directory)
        if cached is not None:
            return cached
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
        self._files[directory] = entries
        return entries

    def _subdirs(self, directory: Path) -> list[Path]:
        cached = self._dirs.get(directory)
        if cached is not None:
            return cached
        out: list[Path] = []
        try:
            with os.scandir(directory) as iterator:
                for entry in iterator:
                    if self._budget <= 0:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            self._budget -= 1
                            out.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            pass
        self._dirs[directory] = out
        return out

    def _is_allowed(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            return False
        for root in self._allowed:
            try:
                if resolved.is_relative_to(root.resolve()):
                    return True
            except OSError:
                continue
        return False
