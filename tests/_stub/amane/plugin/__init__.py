"""Amane 插件接口的测试桩.

只为冒烟测试存在: 字段名与签名照 ``amane/plugin/__init__.py`` 抄, 不含任何实现.
真实主机加载插件时用的是 Amane 自己的类型, 这里替代它以便在没有完整依赖时也能跑通
「动态加载 → 实例化 → fetch」这条链.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

PLUGIN_API_VERSION = "1"


class SourceCapability(StrEnum):
    FILM_METADATA = "film_metadata"
    PLAYBACK = "playback"


class SkipReason(StrEnum):
    NO_HTTP_UPSTREAM = "no_http_upstream"
    MISSING_CREDENTIAL = "missing_credential"


class ConnectivityStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


class ConnectivityOutcome(BaseModel):
    status: ConnectivityStatus
    skip_reason: SkipReason | None = None
    detail: str | None = None

    @classmethod
    def skipped(cls, reason: SkipReason, detail: str | None = None) -> ConnectivityOutcome:
        return cls(status=ConnectivityStatus.SKIPPED, skip_reason=reason, detail=detail)


class FailureReason(StrEnum):
    NETWORK = "network"
    PARSE_ERROR = "parse_error"
    NOT_FOUND = "not_found"


class SourceError(Exception):
    def __init__(self, reason: FailureReason, *, detail: str | None = None) -> None:
        super().__init__(detail or str(reason))
        self.reason = reason
        self.detail = detail


class FilmActor(BaseModel):
    name: str
    gender: str = "unknown"


def film_actors(names: list[str], *, gender: str = "female") -> list[FilmActor]:
    return [FilmActor(name=name, gender=gender) for name in names if name]


@dataclass
class SearchQuery:
    number: str
    file_path: str | None = None
    file_hash: str | None = None
    content_type: str | None = None
    partial_result: object | None = None


@dataclass
class FetchOptions:
    language: str | None = None


class MediaMetadata(BaseModel):
    number: str
    title: str | None = None
    actors: list[FilmActor] = Field(default_factory=list)
    studio: str | None = None
    publisher: str | None = None
    release: str | None = None
    runtime: int | None = None
    tags: list[str] = Field(default_factory=list)
    series: str | None = None
    plot: str | None = None
    poster_urls: list[str] = Field(default_factory=list)
    thumb_urls: list[str] = Field(default_factory=list)
    trailer_urls: list[str] = Field(default_factory=list)
    score: float | None = None
    external_id: str | None = None
    source_url: str | None = None
    directors: list[str] = Field(default_factory=list)
    extrafanart: list[str] = Field(default_factory=list)


class SourceDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    version: str = "builtin"
    api_version: str = PLUGIN_API_VERSION
    capabilities: frozenset[str] = frozenset({SourceCapability.FILM_METADATA})
    content_types: frozenset[str] = frozenset()
    metadata_fields: frozenset[str] = frozenset()
    languages: frozenset[str] = frozenset()
    urls: tuple[str, ...] = ()
    traits: frozenset[str] = frozenset()
    rate_limit: float | None = None


@dataclass(frozen=True)
class PluginContext:
    source_id: str
    data_dir: Path


class EmptyPluginConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FilmSourceProvider(ABC):
    @abstractmethod
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None: ...

    async def check_connectivity(self) -> ConnectivityOutcome | None:
        return None


class _ConfiguredPlugin(ABC):
    config_model: ClassVar[type[BaseModel]] = EmptyPluginConfig

    @classmethod
    @abstractmethod
    def descriptor(cls) -> SourceDescriptor: ...

    @classmethod
    def configuration_model(cls) -> type[BaseModel]:
        return cls.config_model


class FilmSourcePlugin(_ConfiguredPlugin):
    @abstractmethod
    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider: ...


# --- 播放源 (与 src/amane/plugins/api.py 同形) ---------------------------------

#: 进路径的标识 (流的 key, 字幕轨道 id) 的字符集, 与宿主路由层同一个常量.
PATH_SEGMENT_PATTERN = r"^[a-zA-Z0-9._-]{1,64}$"


def _reject_dots(value: str) -> str:
    if value in {".", ".."}:
        raise ValueError("进路径的标识不允许是 . 或 ..")
    return value


PathSegment = Annotated[str, StringConstraints(pattern=PATH_SEGMENT_PATTERN), AfterValidator(_reject_dots)]


class SubtitleTrack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: PathSegment
    label: str
    language: str | None = None


class PlaybackMediaFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    path: str
    size: int | None = None
    content_type: str = "censored"
    mosaic: str | None = None
    has_subtitle: bool = False
    definition: str | None = None
    library_id: int = 1
    library_path: str | None = None


class PlaybackQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata_id: int
    number: str
    title: str | None = None
    actors: list[str] = Field(default_factory=list)
    studio: str | None = None
    publisher: str | None = None
    release: str | None = None
    runtime: int | None = None
    tags: list[str] = Field(default_factory=list)
    series: str | None = None
    plot: str | None = None
    directors: list[str] = Field(default_factory=list)
    source_urls: dict[str, str] = Field(default_factory=dict)
    external_ids: dict[str, str] = Field(default_factory=dict)
    files: tuple[PlaybackMediaFile, ...] = ()
    selected_key: str | None = None


class PlaybackOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: PathSegment
    name: str = Field(min_length=1)
    content_type: str
    seekable: bool = True
    unavailable: str | None = Field(default=None, min_length=1)
    subtitles: tuple[SubtitleTrack, ...] = ()


CacheTtl = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class FilePlaybackTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["file"] = "file"
    path: Path
    content_type: str
    cache_ttl: CacheTtl | None = None


class UpstreamPlaybackTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["upstream"] = "upstream"
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    content_type: str | None = None
    cache_ttl: CacheTtl | None = None


PlaybackTarget = FilePlaybackTarget | UpstreamPlaybackTarget


class PlaybackProvider(ABC):
    @abstractmethod
    async def probe(self, query: PlaybackQuery) -> tuple[PlaybackOffer, ...]: ...

    @abstractmethod
    async def resolve(self, query: PlaybackQuery) -> PlaybackTarget | None: ...

    async def subtitle(self, query: PlaybackQuery, track_id: str) -> str | UpstreamPlaybackTarget | None:
        return None


class PlaybackPlugin(_ConfiguredPlugin):
    @abstractmethod
    def build_playback(self, context: PluginContext, config: BaseModel) -> PlaybackProvider: ...



__all__ = [
    "PLUGIN_API_VERSION",
    "ConnectivityOutcome",
    "ConnectivityStatus",
    "EmptyPluginConfig",
    "FailureReason",
    "FetchOptions",
    "FilePlaybackTarget",
    "FilmActor",
    "FilmSourcePlugin",
    "FilmSourceProvider",
    "MediaMetadata",
    "PlaybackMediaFile",
    "PlaybackOffer",
    "PlaybackPlugin",
    "PlaybackProvider",
    "PlaybackQuery",
    "PlaybackTarget",
    "PluginContext",
    "SearchQuery",
    "SkipReason",
    "SourceCapability",
    "SourceDescriptor",
    "SourceError",
    "SubtitleTrack",
    "UpstreamPlaybackTarget",
    "film_actors",
]
