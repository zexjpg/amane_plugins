# Amane 插件集合

给 [Amane](https://github.com/sqzw-x/amane)（媒体元数据管理服务）写的第三方插件。每个插件一个目录，
源码、说明与打包好的 zip 都在目录内，zip 同时发布在 [Releases](https://github.com/zexjpg/amane_plugins/releases)。

Amane 的插件在服务进程内运行，可以执行任意代码、读写进程有权限的任何文件。**只安装你信任的插件，
装之前先看源码。**

## 关于本仓库

本仓库的代码、测试与文档**全部由 AI 编写与维护**，人工只做验收与发布决定。这样做的结果是：结构统一、
注释密度高、每个边界都写清楚了「为什么不能这么做」。改代码前请先读对应插件目录下的 README——那里
有模块职责、已知坑与二次开发指引。

遇到问题请直接开 Issue，附上任务日志里 `amane.plugin.<插件 ID>` 的那几行（`logs/tasks/task-<id>/task.log`），
定位会快很多。

## 目录结构

```text
amane_plugins/
├── README.md                   本文件
├── LICENSE                     MIT
├── <插件 ID>/                  每个插件一个文件夹，文件夹名必须等于插件 ID
│   ├── README.md               该插件的使用说明 + 开发说明
│   ├── plugin.py               入口，导出 Plugin 类
│   ├── 其它 .py                相对导入的模块（尽量纯标准库）
│   └── <插件 ID>-<版本>.zip    可直接上传的打包产物
├── userscript/                 配套的用户脚本（不是插件，不参与打包）
│   ├── README.md               安装、用法、常见问题
│   ├── amane-float-player.user.js
│   ├── demo/                   本地演示页，用来验证交互
│   └── subtitle/               另一个配套脚本：详情页外挂字幕
│       ├── README.md
│       ├── amane-subtitle.user.js
│       └── demo/
└── tests/                      仓库级公共测试与宿主桩，不是插件、不参与打包
    └── README.md               里面说明了桩的用途与新增测试的放法
```

根目录的一级子文件夹只有三类：**插件文件夹**（名字 = 插件 ID）、**tests**（公共测试）和
**userscript**（浏览器侧的配套脚本，属于前端，不是 Amane 插件，不进 zip、不打 Release 的插件包）。

## 插件列表

| 插件 | 版本 | 能力 | 说明 | 文档 |
|---|---|---|---|---|
| `nfo.local` | 1.1.1 | 影片刮削来源 | 把本地 `.nfo` 当作一路只读刮削来源，并把 nfo 同目录的海报/缩略图/背景图导入 Amane 资源库 | [nfo.local/README.md](nfo.local/README.md) |
| `nas.local` | 0.2.0 | 播放源 | 播放已入库的本机文件，并把同目录的 `vtt` / `srt` / `ass` / `ssa` 字幕转成 WebVTT 挂成字幕轨；不转码 | [nas.local/README.md](nas.local/README.md) |
| `solver.fd2ppv` | 0.3.1 | 影片刮削来源 | fd2ppv.cc 的 FC2 元数据源：标题/发行日/时长/片商/女优/封面/剧照墙。渲染后端可配置——FlareSolverr 兼容 solver 优先，camofox 反检测浏览器兜底，撞 Cloudflare 自动取回页面 | [solver.fd2ppv/README.md](solver.fd2ppv/README.md) |
| `solver.fc2cmadb` | 0.2.2 | 影片刮削来源 | fc2cmadb.com（FC2 无码库）的元数据源：直接拼 `/articles/{番号}` 不走搜索；HTTP 直连优先，登录墙/404 真伪判定走 camofox 渲染兜底；登录 cookie 可选（公开条目无需登录，登录后解锁隐藏条目与女优字段） | [solver.fc2cmadb/README.md](solver.fc2cmadb/README.md) |
| `solver.supjav` | 0.3.0 | 影片刮削来源 | supjav.com（JAV 在线片库，有码/无码/FC2）的元数据源：站内搜索 → 详情页两跳结构，全站在 Cloudflare 后面——撞挑战自动调渲染后端（solver 优先/camofox 兜底）渲染目标页直接取 HTML；覆盖 fc2 / censored / uncensored 三条路由 | [solver.supjav/README.md](solver.supjav/README.md) |
| `solver.supfc2` | 0.3.0 | 影片刮削来源 | supfc2.com 的 FC2 元数据源：撞挑战自动调渲染后端（solver 优先/camofox 兜底）渲染目标页直接取 HTML | [solver.supfc2/README.md](solver.supfc2/README.md) |
| `solver.fc2ppvdb` | 0.4.0 | 影片刮削来源 | fc2ppv-db.com 的 FC2 元数据源（RSC 架构）：撞挑战自动调渲染后端（solver 优先/camofox 兜底）渲染目标页直接取 HTML | [solver.fc2ppvdb/README.md](solver.fc2ppvdb/README.md) |

## 配套脚本

Amane 的插件没有界面权限（只有 `probe` / `resolve` / `subtitle` 三个钩子，不能加路由与页面），
所以「换个播放器界面 / 挂外挂字幕」这类需求只能落在浏览器侧。本仓库放了两个配套脚本，都是纯前端、
不写服务器磁盘、关掉即恢复原样：

| 脚本 | 配合 | 能力 | 文档 |
|---|---|---|---|
| `amane-float-player` | `nas.local` 0.2.0+ | 详情页播放改成浮窗或独立窗口：点文件才加载、关闭即停流、记住播放位置、内置播放面板自动收起 | [userscript/README.md](userscript/README.md) |
| `amane-subtitle` | 任意详情页 | 外挂字幕：迅雷 / SubtitleCat 搜索、试播校对、中英分字号、时间偏移、本地字幕拖入；字幕只画在画面上，不落盘 | [userscript/subtitle/README.md](userscript/subtitle/README.md) |

它不改 Amane 的任何安装文件，关掉就恢复原样。

## 安装

**方式一：上传 zip（推荐）**

1. 打开本仓库的 [Releases](https://github.com/zexjpg/amane_plugins/releases)，下载对应插件的 zip（例如 `nfo.local-1.1.1.zip`）；
2. Amane 里进入「管理 → 插件」，点上传图标选择该 zip；
3. 装好后打开插件开关。

**方式二：放目录**

把插件目录整体复制到 `{Amane 数据目录}/plugins/sources/<插件 ID>/`（目录名必须与插件 ID 完全一致），
然后在插件页点「重新加载」。桌面版数据目录一般是 `%LOCALAPPDATA%\Amane`，Docker 版是容器内的 `/data`。

**用户脚本（可选，需要 ScriptCat 或 Tampermonkey）**：两个脚本互不依赖，按需装。

- 想把详情页播放换成浮窗 / 独立窗口：[`userscript/amane-float-player.user.js`](userscript/amane-float-player.user.js)，见 [userscript/README.md](userscript/README.md)；
- 想给片子挂网上的外挂字幕：[`userscript/subtitle/amane-subtitle.user.js`](userscript/subtitle/amane-subtitle.user.js)，见 [userscript/subtitle/README.md](userscript/subtitle/README.md)。

**装完还要配一步**：影片刮削类插件不会自动参与刮削，需要到「设置 → 影片刮削 → 类型路由」把它加进
对应内容类型的来源列表；再去「字段优先级」决定它排在首位（覆盖在线结果）还是末位（只兜底）。
**播放源类插件不用配路由**：打开开关就会出现在详情页的播放源列表里，多个播放源时可在插件页顶部拖动排序。

## 各插件要配什么

### nfo.local

| 配置 | 建议 |
|---|---|
| 番号查找根目录 | **必填**。填片库根目录，一行一个。库扫描触发的刮削不需要它，但在详情页「重新刮削」时没有文件路径，只能靠它按番号找 nfo |
| 根目录查找深度 | MDCx 的「番号 标题」目录结构用 `1`；扁平目录用 `0` |
| 图片服务端口 | 保持 `0`（随机）即可；只监听 127.0.0.1，地址带随机 token |
| 剧情最大长度 | 默认 `1200`。FC2 的 nfo 常把活动说明与版权声明写进剧情，靠它截断 |

前提：刮削设置里的「下载海报/缩略图」要开着，否则本地图片进不了资源库。

### nas.local

零配置。装完打开开关即可，播放源列表里出现「本机文件」。

字幕靠**文件名**匹配，不需要任何设置：

- `ABC-123.srt`（与视频完全同名）最优先，默认开启；
- `ABC-123.chs.srt`、`ABC-123.zh-CN.srt` 这类带语言后缀的也认，会显示成「简体中文 · 文件名」；
- 同目录（含 `Subs/`、`字幕/` 等子目录）里匹配不上的字幕会以文件名列出，在播放器的字幕菜单里手选。

浏览器不能解码的容器（`mkv` / `avi` / `wmv` / `rmvb` / `ts` / `flv` 等）仍会出现在流列表里，但标注
原因、点播会报错——那是浏览器的限制，不是插件能绕过的。详见 [nas.local/README.md](nas.local/README.md)。

### solver.fd2ppv

依赖**同机运行**的渲染服务（二选一或都配，按 `render_backend` 决定先后）：

| 配置 | 建议 |
|---|---|
| `render_backend` | 默认 `solver`：FlareSolverr 兼容服务优先、camofox 兜底；只想用 camofox 就改成 `camofox` |
| `solver_url` | FlareSolverr 兼容服务的地址（默认 `http://127.0.0.1:8191`） |
| `camofox_url` | camofox-browser 服务地址（默认 `http://127.0.0.1:9377`） |

装完到「设置 → 影片刮削 → 类型路由」把 `solver.fd2ppv` 加进 `fc2` 列表。无登录需求。

### solver.fc2cmadb

| 配置 | 建议 |
|---|---|
| `cookie` | **可选**。公开条目不登录也能刮；要登录隐藏条目和女优字段，粘浏览器 F12 的整条 Cookie 头 |
| `camofox_api_key` | 与容器 `CAMOFOX_API_KEY` 一致；配了 cookie 时用它注入渲染会话 |
| `camofox_url` | 默认 `http://127.0.0.1:9377` |

同样把 `solver.fc2cmadb` 加进 `fc2` 路由。站点对匿名访问会把「登录隐藏条目」伪装成 404，
插件撞 404 会回落渲染确认真伪，确见不到才按未收录处理。

## 常见问题

**明明有 nfo 却刮不到？**
看任务日志 `logs/tasks/task-<id>/task.log` 里有没有 `nfo matched`。没有就说明没找到文件：
库扫描触发的刮削靠「同目录同名」，详情页重刮靠「番号查找根目录」，后者没配就会一直落空。

**图片显示不出来？**
`nfo.local` 是把本地图片经 127.0.0.1 的临时服务交给 Amane 下载。若「刮削时下载海报/缩略图」被关掉，
图片代理对未缓存的内网地址会返回 `400 不支持内网地址`。

**字幕挂不上、或者菜单里只有一条？**
先用 `nas.local/README.md`「七、调试」里的两行脚本看 `discover()` 的输出：`tier` 为 `0`/`1` 说明匹配
成功，只有 `2` 或空列表才说明没认出来。菜单里只有一条通常是同目录只有一条字幕被认出来；两条字幕
同名同语言（例如 `chs.srt` 与 `chs.ass`）会各占一条，不会合并。

**改了插件代码没反应？**
插件是热加载的，改完要在插件页点「重新加载」。正在执行的任务继续用旧实例。

**能同时装两个版本的同一插件吗？**
不能，目录名就是插件 ID，会互相覆盖。

**卸载会不会丢数据？**
卸载只删 `plugins/sources/<插件 ID>/` 下的源码，`plugins/<插件 ID>/` 的运行时数据保留。

## 免责声明

这些插件只做本地数据的读取与整理，不提供、不传播任何受版权保护的内容。所有元数据与图片的版权归
原始站点与权利人所有。请自行确认所在地区的法律与站点条款，仅用于个人媒体库管理。

## 开发

**目录约定**

```text
<仓库根>/
├── <插件 ID>/                 # 目录名必须等于 descriptor 里的 id
│   ├── README.md              # 使用说明 + 开发说明（必须）
│   ├── plugin.py              # 必须存在，导出 Plugin 类
│   ├── 其它模块.py            # 相对导入，纯标准库
│   └── <插件 ID>-<版本>.zip   # 可直接上传的打包产物
└── tests/                     # 跨插件的测试与宿主桩
```

**写插件的基本要求**

- 只 import 标准库、`pydantic` 和 `amane.plugin`；不能带第三方依赖与原生扩展。
- 除 `plugin.py` / `config.py` 外，其余模块尽量不 import amane —— 这样能脱离宿主跑单元测试。
- `fetch()` / `probe()` 在事件循环上调用，任何磁盘或阻塞操作都要 `asyncio.to_thread`。
- 未命中返回 `None`，真正的失败抛 `SourceError(FailureReason.XXX)`；不要 `except Exception: return None`。
- 插件没有数据库、路由、UI 权限。它只能「提供来源」和「提供播放」。

**跑测试**

```bash
python -m unittest discover -s tests      # tests/_stub 是与 amane.plugin 同形的桩
```

**发布新版本**

```bash
# 在仓库根执行: 产物内部保留 "<插件 ID>/" 前缀, Amane 才能建出同名目录
zip -r "<插件 ID>/<插件 ID>-<版本>.zip" "<插件 ID>" -x '*/__pycache__/*' '*.zip'
```

zip 里只放 `<插件 ID>/*.py` 与 `<插件 ID>/README.md`。然后提交、打 tag（`<插件 ID>-v<版本>`）、
发 Release 并附上这个 zip；目录内那份也一起提交，方便直接下载。

## 许可

[MIT](LICENSE) © 2026 zexjpg。可以自由使用、修改、再分发，包括商用；保留版权声明即可。
