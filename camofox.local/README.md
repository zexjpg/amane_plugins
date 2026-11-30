# camofox.local

经 [camofox-browser](https://github.com/jo-inc/camofox-browser) 容器（Camoufox 反检测 Firefox + Playwright）
渲染网页的 amane 刮削来源。当前解析器按 **javdb** 页面结构实现。

## 工作原理

```
amane (host 网络) ──HTTP──▶ camofox-browser (:9377, host 网络)
                             └─ Camoufox (反检测 Firefox, 走 sing-box 代理)
amane 流程: 建标签(搜索页) → 等渲染 → evaluate 取 HTML → 解析出 /v/ 详情链接
          → 同一标签导航详情页 → 取 HTML → parsel 解析 → MediaMetadata → 关标签
```

- 按 `browser_user_id`（默认 `amane`）隔离浏览器会话，**cookie 持久化在
  `/opt/camofox/data/profiles/`**（外挂数据目录），重启不丢，可养 javdb 登录态。
- 搜索结果按番号精确匹配（归一化后比较），无精确命中时回退取首个候选并记日志。
- 未命中返回 `None`（本源没有这条）；camofox 不可达 / 网络故障抛 `SourceError`。
- 番号结果有内存缓存（默认 24h）。

## 安装与启用

1. 本目录已就位 `plugins/sources/camofox.local/`（host 侧 `/opt/amane/data/plugins/sources/`）。
2. 调 `POST /plugins/reload`（或在设置里重载插件）。
3. 在 `config.toml` 的 `[scraping.content_routes]` 各内容类型列表里加入 `camofox.local`，
   不加的路线不会调度本源。
4. 插件设置（设置页自动生成表单）：
   - `camofox_url`：camofox 服务地址（默认 `http://127.0.0.1:9377`）
   - `base_url`：站点根地址（默认 `https://javdb.com`，可换镜像域名）
   - `render_wait_ms` / `api_timeout`：渲染等待与 API 超时
   - `cache_ttl_seconds`：番号缓存时长

## 依赖

- 同机运行 camofox-browser 容器（host 网络 + 代理已配置：见 `/opt/camofox/camofox.env`）。
- 解析用宿主自带 `parsel`，插件零第三方依赖。

## 已知边界

- 只实现了 javdb 的解析；换站点需要按其页面结构改 `_pick_detail` / `_parse_detail`。
- camofox 容器的代理在 `/opt/camofox/camofox.env`（`PROXY_HOST/PROXY_PORT`），改动后需重建容器。

## 登录 cookie 注入

需要登录的站点（如 javdb 部分资源）通过插件设置的「登录 Cookie」注入浏览器会话：

1. 容器侧 `/opt/camofox/camofox.env` 已设 `CAMOFOX_API_KEY`（cookie 导入接口的强制要求）。
2. 插件设置里填 `camofox_api_key`（与容器 env 一致）+ `cookies`（二选一格式）：
   - **JSON 数组**（Playwright 格式，`name`/`value`/`domain` 必填）：
     `[{"name":"...","value":"...","domain":".javdb.com"}]`
   - **Netscape cookie.txt**（浏览器导出原文直接粘贴）
3. 首次刮削时自动一次性导入到 `amane` 会话；cookie 由 camofox persistence 持久化在
   `/opt/camofox/data/profiles/`，容器重启不丢。导入失败只记日志，公开页刮削不受影响。
