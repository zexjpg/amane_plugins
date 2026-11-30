"""camofox.local 插件配置模型.

字段一律用简单标量, 与 amane 设置表单的 JSON Schema 自动渲染兼容.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CamofoxConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camofox_url: str = Field(
        default="http://127.0.0.1:9377",
        title="camofox 服务地址",
        description="camofox-browser 容器的 HTTP 地址. host 网络容器用 127.0.0.1:9377.",
    )
    browser_user_id: str = Field(
        default="amane",
        title="浏览器会话 ID",
        description="camofox 按 userId 隔离会话与 cookie; amane 专用一个会话, 保持默认即可.",
    )
    base_url: str = Field(
        default="https://javdb.com",
        title="站点地址",
        description="刮削目标站点根地址 (当前解析器按 javdb 页面结构实现).",
    )
    render_wait_ms: int = Field(
        default=20000,
        ge=1000,
        le=60000,
        title="渲染等待 (毫秒)",
        description="页面导航后等待渲染稳定的时长上限; 反爬挑战页需要更久.",
    )
    api_timeout: float = Field(
        default=120.0,
        ge=5,
        le=300,
        title="camofox API 超时 (秒)",
        description="单次 camofox HTTP 调用 (建标签/导航/取 HTML) 的超时. 首次冷启动较慢, 建议 ≥120.",
    )
    cache_ttl_seconds: int = Field(
        default=86400,
        ge=0,
        title="结果缓存 (秒)",
        description="同一番号刮削结果的内存缓存时长; 0 关闭缓存.",
    )
    camofox_api_key: str = Field(
        default="",
        title="camofox API 密钥",
        description="cookie 导入接口的 Bearer 密钥, 必须与 camofox.env 的 CAMOFOX_API_KEY 一致; 留空则不导入 cookie.",
    )
    cookies: str = Field(
        default="",
        title="登录 Cookie",
        description=(
            "注入浏览器会话的登录 cookie, 二选一: "
            "① JSON 数组 (Playwright 格式, name/value/domain 必填); "
            "② Netscape cookie.txt 原文 (可直接粘贴浏览器导出文件). "
            "只填需要登录的站点 cookie 即可. 首次刮削时一次性导入, 之后持久在 camofox 会话里."
        ),
    )
