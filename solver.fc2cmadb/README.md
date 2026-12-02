# solver.fc2cmadb —— fc2cmadb.com 插件（amane，solver/camofox 渲染）

给 amane 加一个 fc2cmadb.com（FC2 无码破解库）的 FC2 元数据源。

* 插件 id：`solver.fc2cmadb`
* 版本：**v0.2.2**（2026-12-01 插件 ID 由 unofficialscraper.fc2cmadb → camofox.fc2cmadb → solver.fc2cmadb；渲染由本机 Chrome 改为 solver/camofox 服务）
* 内容路由：仅 `fc2`
* 提供字段：标题、封面、发行日、时长、片商、标签、女优（需登录态）、来源 URL
* **不提供**：简介、剧照墙（站点详情页没有，不编造）
* 来源站点：<https://fc2cmadb.com>

---

## 1. 爬取逻辑（实测结论）

### 1.1 条目可见性分两档，登录态是可选增强而非硬依赖

| 条目类型 | 匿名（无 cookie） | 已登录 |
|---|---|---|
| 公开条目（多数素人号） | ✅ 直接可看，HTTP 直连即可抓 | ✅ 同样可抓 |
| 登录隐藏条目 | ❌ 站点**伪装成 404** | ✅ 可看 |
| 女优字段（Inertia deferred） | ❌ 延迟请求拿不到 | ✅ 能拿到 |

流程（`fetch()`）：

1. 番号归一成数字 → **直接拼详情页 URL** `/articles/{digits}`（本站 video_id 就是番号数字，不走站内搜索——搜索才是登录后的事）；
2. **HTTP 快路径**：WebClient（带缓存 cookie）直连；amane 的 curl_cffi 指纹偶尔被站点误判成年龄验证，此时回退插件自带的 urllib 直连（系统 TLS，实测稳定）；
3. HTTP 429（突发限流）→ 退避重试；HTTP 404 → **可能只是登录隐藏条目**，回落渲染路径确认真伪；
4. 页面没有 Inertia `data-page`（登录墙）→ 回落渲染路径；
5. **渲染路径**：调 camofox 反检测浏览器（见下）拿页面；已登录确认条目不存在 → `decided_absent`（按未收录处理，不误报）；
6. 女优是延迟加载的：拿正文里 `data-page.version` 再发一次 `X-Inertia-Partial-Data: actresses` 请求；失败不阻塞刮削。

### 1.2 登录态怎么来（v0.2.x：粘贴 cookie，不再弹窗登录）

原版弹本机 Chrome 让用户手动登录——容器里没有浏览器，是死代码。现改为
**渲染前把设置里的「登录 cookie」注入 camofox 会话**（`POST /sessions/:id/cookies`，
Bearer `camofox_api_key`），persistence 持久化、重启不丢；渲染后经
`storage_state` 导出回填 `session.json` 供 HTTP 快路径复用。

**不配 cookie 也能用**：公开条目照常抓（快路径直连 + 渲染兜底）；只有
登录隐藏条目会报「需先登录」，女优字段为空。

### 1.3 渲染后端

撞登录墙/挑战时调**同机 camofox-browser**（Camoufox 反检测 Firefox，
`:9377`）：空白标签 → `location.assign` 导航 → PROBE 轮询页面状态：
有 `data-page` 即拿到页面；Inertia Error `status=404` → 条目不存在；
无 data-page 时跳站根读 `auth.user` 区分「登录墙」与「未收录」。
（fc2cmadb 对已登录会话的 Cloudflare 直接放行，实测未撞过挑战。）

---

## 2. 安装 / 配置

1. 目录：`plugins/sources/solver.fc2cmadb/`（目录名 = 插件 ID）
2. amane → 插件热重载（`POST /api/plugins/reload`）
3. fc2 路由勾选 `solver.fc2cmadb`
4. **登录 cookie（可选）**：浏览器 F12 复制整条 Cookie 头粘进插件设置的
   `cookie`，并填 `camofox_api_key`（容器 `/opt/camofox/camofox.env`）——
   登录隐藏条目与女优字段才可用；只刮公开条目可以全留空。

## 3. 设置项

| 字段 | 默认 | 说明 |
|---|---|---|
| `use_http_client` | 开 | HTTP 直连快路径 |
| `use_browser_fallback` | 开 | 直连失败/登录墙时调 camofox |
| `camofox_url` / `camofox_user_id` / `camofox_api_key` | 9377 / 插件 ID / 空 | camofox 服务地址 / 会话隔离 ID / cookie 导入与导出密钥 |
| `cookie` | 空 | 已登录 Cookie 头（HTTP 快路径 + 注入 camofox 会话共用） |
| `session_ttl` | 3600 | 缓存 cookie 有效期 |
| `login_timeout` | 60 | 登录墙等待上限（camofox 版靠 cookie，一般秒回） |
| `refresh_cooldown` | 20 | 渲染全失败后的冷却 |
| `include_actresses` | 开 | 女优延迟加载（需登录态，多一次请求） |
| `verify_number` | 开 | 校验 `article.video_id` 与请求番号一致 |
| `retries` / `request_retries` | 3 | 重试 |
| `debug_dump` / `debug_save_pages` | 开 | 调试日志 / 页面落盘 |

已废弃（保留兼容）：`browser_path`、`browser_headless`、`browser_attempts` 语义沿用。

## 4. 排错

* 「需先登录」→ 粘贴登录 cookie（配合 `camofox_api_key`）；
* 「fc2cmadb 中不存在该条目（已登录确认）」→ 真未收录；
* `debug/` 下有 debug.log 与页面落盘（`debug_save_pages` 开启时）。
