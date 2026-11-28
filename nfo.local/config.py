"""插件配置模型.

字段一律用「逗号或换行分隔的字符串」而不是列表: Amane 的设置表单由 JSON Schema 自动生成,
字符串会渲染成普通输入框, 列表则依赖前端对数组的支持. 解析放在本模块的辅助方法里.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_SPLIT_RE = re.compile(r"[,，\n]+")


def _split(value: str) -> list[str]:
    return [piece.strip() for piece in _SPLIT_RE.split(value) if piece.strip()]


class NfoLocalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nfo_name_patterns: str = Field(
        default="{stem}.nfo,{number}.nfo",
        title="NFO 文件名模板",
        description="按顺序尝试的同目录文件名, 逗号或换行分隔. 可用变量: {stem} 视频文件名(不含扩展名), {number} 番号.",
    )
    fallback_encodings: str = Field(
        default="utf-8-sig,gb18030,big5",
        title="编码回退顺序",
        description="utf-8 解析失败后依次尝试的编码, 逗号分隔.",
    )
    lookup_roots: str = Field(
        default="",
        title="番号查找根目录",
        description="没有关联视频文件时 (例如在影片详情页重新刮削), 在这些目录下按番号找 nfo. 每行一个, 留空表示不查找.",
    )
    root_search_depth: int = Field(
        default=1,
        ge=0,
        le=4,
        title="根目录查找深度",
        description="0 表示只在根目录找; 1 表示再看一层子目录 (MDCx 的「番号 标题」目录结构用 1).",
    )
    max_dirs_per_lookup: int = Field(
        default=20000,
        ge=100,
        le=200000,
        title="单次查找目录上限",
        description="防止误把根目录指到磁盘根时遍历过久.",
    )
    allowed_roots: str = Field(
        default="",
        title="允许读取的根目录",
        description="留空表示不限制. 填写后只读取这些目录下的 nfo, 用于限制插件的读取范围.",
    )
    match_number_prefix: bool = Field(
        default=True,
        title="按番号前缀匹配",
        description="同目录没有同名 nfo 时, 允许匹配以番号开头的 nfo (如「ABC-123 标题.nfo」).",
    )
    unique_nfo_in_dir: bool = Field(
        default=True,
        title="目录内唯一 nfo 兜底",
        description="同目录只有一个 nfo 时直接用它, 不看文件名.",
    )
    strip_number_prefix: bool = Field(
        default=True,
        title="去掉标题里的番号前缀",
        description="MDCx 写出的标题是「番号 标题」, 必须去掉, 否则 Amane 回写 nfo 时会重复叠加.",
    )
    prefer_original_title: bool = Field(
        default=False,
        title="优先使用 originaltitle",
        description="开启后标题取 nfo 的 <originaltitle> (通常是日文原名), 等价于 MDCx 的「读取 nfo 并更新」.",
    )
    use_original_title_as_fallback: bool = Field(
        default=True,
        title="标题是番号时回退到 originaltitle",
        description="实测 MDCx 的 <title> 常常就是番号本身, 此时用 <originaltitle> 当标题, 否则会把番号当标题写进库.",
    )
    use_original_plot_as_fallback: bool = Field(
        default=True,
        title="剧情为空时用 originalplot",
        description="nfo 只有日文剧情、没有中文剧情时, 用 <originalplot> 补上.",
    )
    actor_gender: Literal["female", "unknown", "male"] = Field(
        default="female",
        title="演员默认性别",
        description="nfo 的 actor 没有性别字段, 只能按内容类型给一个默认值.",
    )
    drop_technical_tags: bool = Field(
        default=True,
        title="过滤技术类标签",
        description="去掉分辨率、中文字幕、无码/破解/流出等文件名相位标签, 避免污染 Amane 的标签体系.",
    )
    extra_tag_filter: str = Field(
        default="",
        title="额外过滤的标签",
        description="逗号分隔, 命中的标签直接丢弃.",
    )
    drop_number_prefix_tags: bool = Field(
        default=True,
        title="丢弃与番号首段同名的标签",
        description="例如 FC2-xxxx 的 nfo 里常有一个 FC2 标签, 与番号重复且没有信息量.",
    )
    plot_max_chars: int = Field(
        default=1200,
        ge=0,
        le=20000,
        title="剧情最大长度",
        description="FC2 的剧情常把活动说明与版权声明一起写进来; 按段落边界截断, 0 表示不截断.",
    )
    merge_cd_images: bool = Field(
        default=True,
        title="合并多 CD 分集的图片",
        description="同一番号的各分集在 Amane 里共用一条元数据, 把兄弟分集的背景图并入 extrafanart.",
    )
    external_id_fields: str = Field(
        default="javdbid,dmmid,fc2id",
        title="外部 ID 字段优先级",
        description="按顺序取第一个存在的 <xxxid> 写入 external_id, 逗号分隔.",
    )
    use_image_urls: bool = Field(
        default=True,
        title="回传 nfo 里的图片地址",
        description="只回传 http(s) 地址 (Amane 的资源库不接受本地路径).",
    )
    serve_local_images: bool = Field(
        default=True,
        title="把 nfo 同目录的本地图片作为图片来源",
        description="扫描 {视频名}-poster/-thumb/-fanart 与 poster.jpg / extrafanart 目录, 经只监听 127.0.0.1 的临时服务交给 Amane 下载入库.",
    )
    prefer_local_images: bool = Field(
        default=True,
        title="本地图片优先于 nfo 里的图片地址",
        description="关闭则先用 nfo 里写的在线图片, 本地图只作兜底.",
    )
    image_max_extrafanart: int = Field(
        default=10,
        ge=0,
        le=50,
        title="extrafanart 上限",
        description="extrafanart 目录最多读取多少张; 0 表示不读.",
    )
    image_server_port: int = Field(
        default=0,
        ge=0,
        le=65535,
        title="图片服务端口",
        description="0 表示由系统分配空闲端口; 只监听 127.0.0.1, 地址里带随机 token.",
    )
    cache_ttl_seconds: int = Field(
        default=300,
        ge=0,
        le=86400,
        title="解析缓存(秒)",
        description="同一文件在 mtime/size 未变时复用解析结果; 0 表示不缓存.",
    )
    index_ttl_seconds: int = Field(
        default=600,
        ge=0,
        le=86400,
        title="根目录索引缓存(秒)",
        description="按番号查找时先给根目录建号索引; 该索引在这段时间内复用. 首次查找会扫一遍目录, 云盘路径可能较慢, 0 表示不缓存.",
    )

    def patterns(self) -> list[str]:
        patterns = _split(self.nfo_name_patterns) or ["{stem}.nfo", "{number}.nfo"]
        return patterns

    def encodings(self) -> list[str]:
        return _split(self.fallback_encodings) or ["utf-8-sig"]

    def roots(self) -> list[str]:
        return _split(self.lookup_roots)

    def allowed(self) -> list[str]:
        return _split(self.allowed_roots)

    def extra_filters(self) -> list[str]:
        return _split(self.extra_tag_filter)

    def external_id_order(self) -> list[str]:
        return [name.casefold() for name in _split(self.external_id_fields)]
