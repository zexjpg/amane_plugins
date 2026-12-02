# camofox.fd2ppv —— fd2ppv.cc 插件（amane，camofox 渲染）

给 amane 加一个 fd2ppv.cc 的 FC2 元数据源。

* 插件 id：`camofox.fd2ppv`
* 版本：**v0.3.0**（2026-12-01 渲染后端可配置：solver 优先 + camofox 兜底）
* 内容路由：仅 `fc2`
* 提供字段：标题、发行日、时长、片商、标签、女优、封面（`poster_urls` + `thumb_urls` 同值）、剧照墙（`extrafanart`）、来源 URL
* 来源站点：<https://fd2ppv.cc>

---

## 0. v0.2.0 变更：浏览器兜底从「本机 Chrome」改为「camofox 服务」

原 v0.1.0 在撞 Cloudflare 时**拉起本机 Chrome**（手写 CDP 客户端）过挑战。
但 amane 实际跑在 Armbian 服务器的容器里——`find_browser()` 永远落空，
浏览器兜底是**死代码**。

v0.2.0 把内嵌的 544 行 CDP 模块整体替换为约 240 行的 **camofox-browser
客户端**（纯标准库 urllib），调用同机的 camofox-browser 服务
（Camoufox 反检测 Firefox + Playwright，host 网络，HTTP `:9377`，
出站走 sing-box 代理）完成渲染：

* `browser_fetch()` 的**签名与返回 dict 与原版完全一致**，插件主体零改动；
* 新增设置项：`camofox_url` / `camofox_user_id` / `camofox_api_key`；
* 旧浏览器设置项（`browser_headless` / `browser_path` / `browser_profile` /
  `browser_proxy`）保留但**已废弃**（描述标注，兼容旧配置不报错）；
* 渲染流程：开空白标签 → `location.assign` 触发导航（**不等同步 goto**，
  避免 Cloudflare 对深链接「罚站」时建标签直接超时销毁）→ 轮询取 HTML
  → 挑战页继续等 / 过半重新导航一次 → 放行后取 DOM + UA + cookie。

### v0.3.0：渲染后端可配置（solver 优先）

`render_backend` 设置项决定渲染链路：

* **`solver`（默认）**——先经 FlareSolverr 兼容服务（`solver_url`，默认
  `http://127.0.0.1:8191`）`request.get` 全渲染，一次拿到成品页面；失败/被拦
  自动落到 camofox 兜底。实测 TRAWL v1.12（FlareSolverr 兼容实现）对
  fd2ppv 挑战一次通过（约 18s）。
  * ⚠ FlareSolverr 系 API **不支持外部注入 cookie**（无 cookies/headers 参数）
    ——fd2ppv 无登录需求，不受影响；cf_clearance 由 solver 自己过盾拿到。
  * ⚠ `solver_session` 实测 TRAWL 的 session 会 `Scrape deadline exceeded`，
    **保持留空**（无会话模式，每次新起实例）。
* **`camofox`**——只用 camofox 渲染（v0.2.x 的行为）。

实测注意：solver 拿到的 `cf_clearance` 与普通 HTTP **不通用**（新 CF 的
clearance 绑 TLS/浏览器指纹，IP+UA 一致也复用不了），所以 solver/camofox
都只做全渲染，不做「拿 cookie 供 HTTP 复用」。

### camofox 侧的前置条件

* 同机运行 camofox-browser 容器（`http://127.0.0.1:9377`），见
  `/opt/camofox/`（env / config 外挂，persistence 持久化在
  `/opt/camofox/data/profiles/`）；
* 出站代理由容器 `/opt/camofox/camofox.env`（`PROXY_HOST/PROXY_PORT`）统一配置；
* `camofox_api_key` 填容器的 `CAMOFOX_API_KEY` 后可导出 `cf_clearance`
  供 HTTP 直连复用（省浏览器调用）；不填则每次撞挑战都走 camofox 渲染，
  **仍能出数据，只是慢**。

### 实测注意（2026-11-30）

* fd2ppv.cc **首页**对该出口直接放行；**详情页** `/articles/*` 挂 managed
  challenge。Camoufox 指纹质量很高（bot.sannysoft 30/31），但挑战能否
  自动放行取决于**出口 IP 信誉**：机房 IP 反复测试被 CF 罚站后，连首页
  都会临时 522/超时。表现是 `debug.log` 里「camofox 始终停在挑战页」，
  插件优雅回落 `None`（未命中），**不会崩溃也不会拖死任务**。
* 缓解：换 sing-box 出口节点 / 等处罚冷却；或对该站改走
  「人工开 VNC 过一次盾 + persistence 养 clearance」路线。

---

## 1. 这个站点是怎么工作的（全部为实测结论）

### 1.1 番号可以直接拼 URL，不用搜索

详情页是 `/articles/{数字}`，**数字就是 FC2 番号的数字**——至少在 FC2-PPV-4989610、
4989588 上成立。所以本插件**不走站内搜索**，一跳直达详情页：

```
FC2-PPV-4989610  →  https://fd2ppv.cc/articles/4989610
```

这是最稳的发现方式。

### 1.2 ⚠ Cloudflare managed challenge

详情页整片挂在 Cloudflare **托管挑战**后面。实测：

| 手段 | 结果 |
|---|---|
| curl_cffi 任意指纹 / 无头 Chrome | **403 挑战页**（拿不到数据） |
| **camofox（Camoufox 反检测 Firefox）** | 指纹层全部通过；挑战是否自动放行取决于出口 IP 信誉 |

`cf_clearance` 是 **HttpOnly** 的（`document.cookie` 读不到），v0.2.0 经
camofox 的 `GET /sessions/:userId/storage_state`（Bearer `CAMOFOX_API_KEY`）
导出。

流程：

1. 平时走**普通 HTTP**；
2. 撞到挑战（403，或 HTTP 200 但正文是挑战页）→ **调 camofox 渲染详情页**：
   空白标签 → `location.assign` 导航 → 轮询挑战放行 → 取回 DOM + cookie + UA，
   渲染与过盾一次完成；
3. 拿到 `cf_clearance` → 连同 UA **成对**写入 `cf_session.json`，本次请求不消耗重试，
   直接拿 cookie + 同一 UA 重试；
4. `session_ttl`（默认 **3600 秒**）内所有请求复用该会话，**不再调 camofox**。

关键：`cf_clearance` 与 **出口 IP + UA 绑定**。camofox 走 sing-box 出口，
amane 的普通 HTTP 若走不同出口，缓存的 cookie 对 HTTP 直连无效——表现为
每个任务都重新走一次 camofox 渲染（仍能出数据，只是慢）。要么给 amane 配
同一代理出口，要么接受每次渲染。

### 1.3 详情页字段（服务端渲染的静态 HTML）

| 字段 | 来源（CSS 选择器 / 标签） | 实测（4989610） |
|---|---|---|
| 番号 | `.work-title` 文本 | `4989610` |
| 发行日 | JSON-LD `datePublished` / 页面日期 | `2026-10-09` |
| 时长 | `.work-meta`「収録時間」，`H:MM:SS` → 分钟 | `00:58:46` → `58` |
| 片商 | `.work-meta`「販売者」（值为 `不詳` 时取 `None`） | `ひらめき無無剣` |
| 女优 | `.artist-name` 文本（`不詳` 自动过滤） | `元アイドルちゃん`、`来栖ユリ` |
| 标签 | `.work-tags`（常为空 div，容错） | 常无 |
| 封面 | `.work-photos` 里**含 `contents.fc2.com` 的那条**（官方封面） | `storage201000.contents.fc2.com/…` |
| 剧照 | `.work-photos` 里**其余**条目（`xximgs.cc`，2–11 张） | 2 张 |

两个实测容易踩的坑（插件都已容错，绝不编造）：

1. `.work-tags` 常常是**空 div**（无标签的正常作品很多）；`.artist-name` 常为 `不詳`。
2. `.artist-tags` 是**女优画像的标签**（如「剛毛風俗在籍…」），**不是作品标签**，
   插件不会拿它当 `tags`。

### 1.4 封面 / 剧照的坑（还原包裹)

`.work-photos` 里的 FC2 官方封面**可能被 `contents-thumbnail2.fc2.com/w276/` 包裹**
（缩略包装），需还原成真实 storage 域名，否则图片 404。插件内置
`_canonical_image_url` 处理这种包裹（与 `esl1.supfc2` 同一套逻辑）。

封面写进 `poster_urls` / `thumb_urls`（同值）；剧照写进 `extrafanart`，封面不混进去。

### 1.5 实测对照（原 v0.1.0 桌面版真机，2026-10-09）

| 番号 | 结果 |
|---|---|
| FC2-PPV-4989610 | 标题 / 发行日 2026-10-09 / 时长 58 / 片商 / 3 标签 / 女优 + 封面 1 + 剧照 2 |
| FC2-PPV-4989588 | 稀疏页（无标签、女优为 `不詳`），**不崩溃**，如实留空 |
| FC2-PPV-99999999 | 未收录 → 返回 `None`，无报错 |

在 amane 里实测，本插件补上了 fc2 官方源缺失的 **女优 / 发行日 / 时长** 字段。

---

## 2. 安装 / 升级（服务器部署）

1. 目录：amane 数据目录 `plugins/sources/camofox.fd2ppv/`
   （服务器上为 `/opt/amane/data/plugins/sources/camofox.fd2ppv/`，
   目录名必须与 id 一致）
2. amane → **管理 → 插件** 热重载（或 `POST /api/plugins/reload`）
3. 把 `camofox.fd2ppv` 加进 fc2 路由：

   ```toml
   [scraping.content_routes]
   fc2 = ["unofficialscraper.fc2cmadb", "camofox.fd2ppv"]
   ```

4. 撞挑战时自动调 camofox 渲染；配了 `camofox_api_key` 的还会把
   `cf_clearance` 缓存进 `cf_session.json` 供后续 HTTP 复用。

---

## 3. 设置项（全部可在 amane 面板里改）

**常用**

| 字段 | 默认 | 说明 |
|---|---|---|
| `include_cover` | 开 | 把官方封面写进 `poster_urls` / `thumb_urls` |
| `include_gallery` | 开 | 把剧照墙（xximgs 图）写进 `extrafanart` |
| `include_tags` | 开 | 把作品标签写进 `tags` |
| `include_actresses` | 开 | 把 `.artist-name` 写进 `actors`；「不詳」自动过滤 |
| `max_tags` | 0 | 标签上限，0 = 不限 |
| `drop_category_tag` | 开 | 剥掉与「カテゴリ」同名的标签项 |

**camofox（v0.2.0 新增）**

| 字段 | 默认 | 说明 |
|---|---|---|
| `camofox_url` | `http://127.0.0.1:9377` | camofox-browser 服务地址；同机保持默认 |
| `camofox_user_id` | 空 | 浏览器会话隔离 ID（cookie/持久化按它隔离）；留空用插件 ID |
| `camofox_api_key` | 空 | 填 `CAMOFOX_API_KEY` 后可导出 `cf_clearance` 复用；留空则每次撞挑战都走渲染 |

**Cloudflare / 会话**

| 字段 | 默认 | 说明 |
|---|---|---|
| `session_ttl` | 3600 | `cf_clearance` 复用秒数，过期才重新走 camofox |
| `browser_fallback` | 开 | 撞挑战时调 camofox 渲染；关掉则撞墙直接失败 |
| `challenge_timeout` | 45 | 单次过挑战等待上限（秒） |
| `cookie` | 空 | 手工填 `cf_clearance=...`；必须与 `user_agent` 配套 |
| `user_agent` | 空 | 手工指定 UA；过 CF 时须与 cookie 成对 |

**已废弃（保留兼容，插件忽略）**：`browser_headless` / `browser_path` /
`browser_profile` / `browser_proxy`。

**网络 / 诊断**

| 字段 | 默认 | 说明 |
|---|---|---|
| `request_retries` | 2 | 普通请求失败后的重试次数 |
| `request_retry_delay` | 1.5 | 重试起始间隔，逐次递增 |
| `report_misses` | 关 | 未命中抛 `SourceError` 让 Amane 记录，而非静默 None |
| `debug_dump` | 关 | 写 `debug/debug.log` |
| `debug_save_pages` | 关 | 页面落盘便于排查 |

> ⚠️ **出口一致性**：camofox 走 sing-box 出口。若 amane 普通 HTTP 走直连
> （另一出口），缓存的 `cf_clearance` 对 HTTP 永远无效 → 每个任务都重新走
> camofox 渲染。要么 amane 配同一代理出口，要么接受每次渲染（能出数据）。

---

## 4. 排错

调试产物（`debug_dump` 开启后）：

```
{数据目录}/plugins/camofox.fd2ppv/
    debug/debug.log              # 每一步流程 + camofox 诊断
    debug/cloudflare.last.html   # 最后一次渲染拿到的页面（过没过一目了然）
    debug/<番号>.html            # 落盘的详情页原文
    cf_session.json              # cf_clearance + UA 会话
```

**排查顺序**

1. `debug/debug.log` —— 看有没有「过挑战成功：cookies=… cf_clearance=有」。
   没有 说明挑战没过，看 `debug/cloudflare.last.html` 是不是「Just a moment…」。
2. 「camofox 始终停在挑战页」→ 出口 IP 信誉问题：换 sing-box 节点 /
   等冷却；确认 camofox 容器存活（`curl http://127.0.0.1:9377/health`）。
3. 「camofox 渲染失败：…」→ camofox 服务不可达：查 `camofox_url` 与容器。
4. 详情页拿到了但字段是空的 → 看 `debug/<番号>.html` 里对应选择器有没有命中的数据。
5. 任务报告的 `reason`：
   - `cloudflare_challenge` → camofox 没过挑战（多与出口 IP 有关）
   - `no_usable_metadata` → 页面拿到了但没解析出标题，看保存的 HTML

---

## 5. 已知限制

* 只覆盖 `fc2`（这个站只有 FC2 内容）。
* 标签、女优常为空属站点自身数据问题，插件如实留空，不编造。
* 挑战能否自动放行取决于 camofox 出口 IP 的信誉（机房 IP 可能被 CF 罚站）；
  放不了行时插件回落 `None`，不崩溃、不拖死任务。
* camofox 的会话按 `camofox_user_id` 持久化在服务端，容器重启不丢；
  `cf_clearance` 过期后自动重新走渲染。

---

## 6. 开发自测

```bash
# 离线单测（原 25 项，解析与编排逻辑未动）
python -m pytest tests/test_fd2ppv_parse.py -q

# camofox 管线实测（需可达 camofox 服务；见工作区 test_local_camofox.py）
python test_local_camofox.py
```
