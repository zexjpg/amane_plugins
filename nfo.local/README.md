# nfo.local —— 把本地 NFO 当作 Amane 的刮削来源

把 MDCx（Movie_Data_Capture）等工具维护好的 `.nfo` 当成一路**只读**的元数据来源接进 Amane。  
它在聚合链里的地位和 javdb、dmm 完全一样：字段按你配置的优先级取用，缺的字段留给在线来源补齐。

- **只读**：不写回 nfo、不改动视频旁边任何文件。
- **零网络**：不发任何对外请求；连通性检测报「不经 HTTP」，网络检测页不会标红。
- **未命中返回空**：本地没有 nfo 时安静跳过，不抛异常、不让任务失败。
- **带上本地图片**：nfo 同目录的 poster / thumb / fanart 会经一个只监听 127.0.0.1 的临时服务交给  
  Amane 下载入库（见「图片链路」）。

插件 ID `nfo.local`，能力 `film_metadata`，不限定内容类型（有码 / 无码 / FC2 / 同人 都能加入路由）。

```text
nfo.local/
├── plugin.py       Plugin 声明、Provider、字段映射（唯一 import amane 的文件）
├── config.py       配置模型（自动生成设置表单）
├── locator.py      nfo 定位、番号归一、标题清洗（纯标准库）
├── nfo_parser.py   容错解析器（纯标准库）
├── images.py       本地图片发现 + 临时 http 服务（纯标准库）
└── README.md
```

依赖边界：除 `plugin.py` 与 `config.py` 外，其余模块只 import 标准库，可以脱离 Amane / pydantic  
单独测试。**不要在 `locator.py` / `nfo_parser.py` / `images.py` 里 import amane**——那会让这三个  
模块没法独立跑测试。

---

## 一、安装与生效

插件目录必须名为 `nfo.local`，且包含 `plugin.py`。两种安装方式：

1. **上传 zip**：从 [Releases](https://github.com/zexjpg/amane_plugins/releases) 下载 `nfo.local-<版本>.zip`（本目录内也有一份同名 zip），
   在「管理 → 插件」上传。zip 根或唯一顶层目录内必须含 `plugin.py`。
2. **放目录**：整个目录复制到 `{数据目录}/plugins/sources/nfo.local/`，插件页点「重新加载」。

装好后的三步：

1. 插件卡片开关打开；
2. 「设置 → 影片刮削 → 类型路由」把 `nfo.local` 加进对应内容类型；
3. 「字段优先级」决定它覆盖在线结果（放首位）还是只兜底（放末位）。

命令行等价操作（**端口以实际部署为准**，见下面「端口从哪来」）：

```bash
BASE=http://127.0.0.1:8000          # 换成你自己的地址与端口
TOKEN=<你的 API token>
curl -X POST "$BASE/api/plugins/reload" -H "Authorization: Bearer $TOKEN"
curl -X PATCH "$BASE/api/plugins/nfo.local" \
     -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"config":{"lookup_roots":"W:/FC2"}}'
```

**端口从哪来**（插件不读、也不假设服务端地址，这一节只影响你手工调 API）：

| 部署方式 | 端口来源 | 默认 |
|---|---|---|
| 源码 / 桌面端 | 环境变量 `AMANE_PORT`（桌面端也可在 `desktop.env` 里写，改完需「重启服务器」） | `8000` |
| Docker | `compose.yaml` 的端口映射（容器内仍是 `AMANE_PORT`） | `8000:8000` |
| 局域网访问 | 另需 `AMANE_HOST=0.0.0.0`（默认只接受本机） | `127.0.0.1` |

不确定实际端口时：看桌面端托盘菜单打开的地址、或 `logs/app.log` 里的启动行、或直接
`curl http://127.0.0.1:<端口>/api/health` 试探（返回 `{"status":"ok"}` 即对）。

改完代码要**重新加载**才生效；正在跑的任务继续用旧实例。

---

## 二、它怎么找 nfo

`locator.NfoLocator.find(file_path, number)`，按顺序命中即停：

| 顺序 | 规则        | 说明                                                   |
| -- | --------- | ---------------------------------------------------- |
| 1  | 与视频同名     | `ABC-123 CD1.mp4` → `ABC-123 CD1.nfo`（大小写不敏感）        |
| 2  | 文件名模板     | `nfo_name_patterns`，默认 `{stem}.nfo` / `{number}.nfo` |
| 3  | 同目录以番号开头  | `ABC-123 标题.nfo`；分隔符之后才算，不会把 `ABC-1234` 认成 `ABC-123` |
| 4  | 同目录唯一 nfo | 目录里只有一个 nfo 时直接用（多分片 GIFT 文件靠这条）                     |
| 5  | 根目录号索引    | `lookup_roots` 下逐层建索引，供「详情页重刮」用                      |

**两种入口的差别（最容易踩的坑）**：

- 库扫描触发的刮削带 `media_file_id` → `query.file_path` 有值 → 走 1–4，不需要任何配置；
- **详情页/批量的重新刮削没有文件路径** → 只能走第 5 条，必须配 `lookup_roots`。  
  没配就会「明明有 nfo 却刮不到」。

**号索引**：`build_index()` 把根目录（含 `root_search_depth` 层子目录）里的 nfo 建成  
`{文件名小写: 路径}`。索引有 TTL（`index_ttl_seconds`）并用线程锁保护——批量重刮并发进来时，  
同一个根目录只扫一次。实测成本：本地库 0.0s/14 条，CloudDrive 的 115 挂载点 37.9s/167 条。  
**快的库放前面**，命中即短路，不会继续扫后面。

多 CD 的取舍：`pick_from_index` 在多个候选中取**文件名最短**的那个（通常是主文件/cd1）。

---

## 三、番号归一

MDCx 写 `<num>` 的写法与 Amane 从文件名解析出的番号常常不同，三个函数各管一件事，别混用：

| 函数                 | 用途                          | 例子                                                               |
| ------------------ | --------------------------- | ---------------------------------------------------------------- |
| `number_key()`     | 等价判断：去分隔符、大写、`FC2PPV`→`FC2` | `fc2-ppv 4861886` ≡ `FC2-4861886`                                |
| `number_pattern()` | 生成锚定正则，用于文件名匹配              | `FC2-4861886` 命中 `fc2-ppv 4861886-C-cd1.nfo`，但不命中 `FC2-48618861` |
| `is_number_like()` | 判断文本是否「只有番号」                | `<title>FC2-1013835</title>` → true（这样的标题要丢弃）                    |

`number_pattern()` 的规则：把番号拆成字母数字段，段间允许 `[\s._-]*`；`FC2` 之后额外允许  
`PPV`；结尾用 `(?![0-9A-Za-z])` 挡住「多一位」的情况。这就是「`ABC-123` 不命中 `ABC-1234`」的来源。

---

## 四、解析器

|                                                 |        |
| ----------------------------------------------- | ------ |
| \`nfo_parser.parse_nfo(content, ...) -> NfoData | None\` |

### 为什么不用 XML 解析器

真实 nfo 存在未闭合标签、裸 `&`、CDATA 与转义混用。MDCx 自己也是先剥 `<![CDATA[` 再用 HTML 解析器，  
所以这里同样用 `html.parser` 建一棵容错树：

1. 去掉 BOM，剔除 `<![CDATA[` 与 `]]>` 字面量；
2. 用 `_TreeBuilder`（继承 `HTMLParser`）建树，`<br>` 直接转成换行写进父节点文本；
3. 不匹配的结束标签、未闭合的开始标签都不报错。

### 一个必须知道的坑：`<title>` 是 RCDATA

Python 3.13+ 的 `html.parser` 把 `<title>`/`<textarea>` 当 RCDATA：**一个没闭合的 `<title>`  
会把整份 nfo 吞成一段文本**，后面的 plot / tag 全丢。因此 `_TreeBuilder` 覆写了  
`set_cdata_mode()` 让它不进入 CDATA 模式。签名写成 `*args, **kwargs` 是为了兼容不同 Python  
版本对 `escapable` 参数位置的差异。

### 字段规则（复刻 MDCx 的 `get_nfo_data`）

| nfo                                           | 字段                           | 处理                                                        |
| --------------------------------------------- | ---------------------------- | --------------------------------------------------------- |
| `<title>`                                     | `title`                      | 去番号前缀、去 `CD1` 结尾；**内容是番号时丢弃**                             |
| `<originaltitle>`                             | `title`（回退）                  | 标题是番号/空时用它，并去掉 `\| FC2電子市場` 这类站点尾注                        |
| `<plot>` / `<outline>`                        | `plot`                       | CDATA、`<br>` 还原、去「由 XX 提供翻译」、去重复日文段、按 `plot_max_chars` 截断 |
| `<originalplot>`                              | `plot`（回退）                   | 中文剧情为空时用                                                  |
| `<actor><name>`                               | `actors`                     | 有 `<name>` 只认它（否则 `<type>Actor</type>` 会混进名字）             |
| `<director>`                                  | `directors`                  | 按逗号/顿号拆分                                                  |
| `<tag>`（无则 `<genre>`）                         | `tags`                       | 见「标签清洗」                                                   |
| `<release>` → `<releasedate>` → `<premiered>` | `release`                    | 统一补零成 `YYYY-MM-DD`                                        |
| `<runtime>`                                   | `runtime`                    | 取数字（分钟）；`1:58:00` 换算；≥1000 按秒处理                           |
| `<rating>`                                    | `score`                      | >10 视为百分制                                                 |
| `<studio>` → `<maker>`                        | `studio`                     |                                                           |
| `<publisher>` → `<label>`                     | `publisher`                  |                                                           |
| `<series>`                                    | `series`                     | 没有时退回 `<set>`，但**跳过与演员同名的那一项**                            |
| `<poster>` / `<cover>` / `<trailer>`          | 图片/预告片                       | 仅当值是 http(s)                                              |
| `<xxxid>`                                     | `external_id` + `source_url` | 值是 URL 时取末段作 ID；「只是把番号再写一遍」的值跳过                           |

### 标签清洗

`clean_tags()` 依次丢弃：

1. 技术相位词：分辨率（4K/1080P…）、编码（AVC1/HEVC…）、中文字幕、无码/破解/流出、高清、蓝光…
2. 占位词：`无`、`無`、`其他`；
3. **与番号首段同名**的标签（`FC2-xxxx` 的 `FC2`）；
4. `演员: 名字` / `片商: xxx` 这类伪标签（含 `:`/`：`，或命中已知前缀）；
5. 与演员同名的标签；
6. 配置里的 `extra_tag_filter`。

为什么不放过技术词：Amane 的 `tags` 是分类实体，会参与 facet 合并与筛选，混进 `1080P`  
会把标签页做成垃圾场。分辨率/中字/无码这些信息在 Amane 里由文件自己表达。

---

## 五、图片链路

Amane 的 `ResourceStore.resolve_source()` 只接受 http(s)，本地路径进不来。所以插件自带一个  
**只监听 127.0.0.1** 的临时服务（`images.LocalImageServer`）：

1. `find_images()` 找 `{视频名}-poster/-thumb/-fanart`、`poster.jpg`/`cover.jpg`/`folder.jpg`、  
   `thumb.jpg`、`fanart.jpg`/`backdrop.jpg`、`extrafanart/` 目录（取前 N 张）；
2. `url_for(path)` 登记该文件并返回 `http://127.0.0.1:<端口>/i/<token>/<urlencoded 绝对路径>`；
3. 刮削期 `materialize_images` 把它当外链下载，落进 `data/resources/xx/<hash>.jpg`，  
   写入 `resources` 表（url → 文件）；
4. 之后界面取图走 `/api/resources/proxy?url=...`，**命中缓存直接发本地副本**，与本服务是否还在无关。

多 CD：各分集在 Amane 里属于同一条元数据，`find_cd_siblings()` 把兄弟分集的背景图并进  
`extrafanart`，否则刮到哪集就只剩哪集的图。

`fanart` 在 Amane 没有独立字段（整理时 fanart 由 thumb 重写），所以本地背景图统一并入 `extrafanart`。

**必须满足的前提**：刮削设置里的「下载海报/缩略图」要开着。Amane 的图片代理对**未缓存**的内网  
地址会直接回 `400 不支持内网地址`，只有先下载进资源库，界面才拿得到图。

服务安全边界：只绑 `127.0.0.1`、路径含随机 token、且**只服务 `url_for()` 登记过的文件**——  
即使 token 泄露，也拿不到目录里的其它内容。

---

## 六、配置项

| 配置                     | 默认                        | 作用                                   |
| ---------------------- | ------------------------- | ------------------------------------ |
| NFO 文件名模板              | `{stem}.nfo,{number}.nfo` | 逗号或换行分隔；`{stem}` 视频名，`{number}` 番号   |
| 编码回退顺序                 | `utf-8-sig,gb18030,big5`  | utf-8 解不出时依次尝试                       |
| 番号查找根目录                | 空                         | **详情页重刮必填**，一行一个                     |
| 根目录查找深度                | `1`                       | 0 只找根目录；1 看一层子目录（MDCx 的「番号 标题」结构用 1） |
| 单次查找目录上限               | `20000`                   | 防止根目录填成磁盘根                           |
| 允许读取的根目录               | 空                         | 填了就只读这些目录下的 nfo                      |
| 按番号前缀匹配                | 开                         | 同目录没有同名 nfo 时按番号找                    |
| 目录内唯一 nfo 兜底           | 开                         | 多分片文件靠这条                             |
| 去掉标题里的番号前缀             | 开                         | 关掉会导致回写 nfo 时叠成「番号 番号 标题」            |
| 优先使用 originaltitle     | 关                         | 开启后标题取日文原名                           |
| 标题是番号时回退 originaltitle | 开                         | MDCx 抓不到站点标题时会只写番号                   |
| 剧情为空时用 originalplot    | 开                         |                                      |
| 演员默认性别                 | `female`                  | nfo 无性别字段                            |
| 过滤技术类标签                | 开                         |                                      |
| 额外过滤的标签                | 空                         | 逗号分隔                                 |
| 丢弃与番号首段同名的标签           | 开                         |                                      |
| 剧情最大长度                 | `1200`                    | 按段落截断；0 不截断                          |
| 合并多 CD 分集的图片           | 开                         |                                      |
| 外部 ID 字段优先级            | `javdbid,dmmid,fc2id`     |                                      |
| 回传 nfo 里的图片地址          | 开                         |                                      |
| 把 nfo 同目录的本地图片作为图片来源   | 开                         |                                      |
| 本地图片优先于 nfo 里的图片地址     | 开                         |                                      |
| extrafanart 上限         | `10`                      |                                      |
| 图片服务端口                 | `0`                       | 0 = 系统分配；重启后端口与 token 会变             |
| 解析缓存(秒)    | `300` | 按 mtime/size 失效 |
| 根目录索引缓存(秒) | `600` | 0 = 不缓存（每次都扫）   |

配置值一律用「逗号或换行分隔的字符串」，而不是数组：设置表单由 JSON Schema 生成，字符串渲染成  
普通输入框最稳。

---

## 七、运行期行为

| 关注点  | 现状                                                                                                                 |
| ---- | ------------------------------------------------------------------------------------------------------------------ |
| 线程   | 所有磁盘操作在 `asyncio.to_thread` 里跑，不阻塞事件循环                                                                             |
| 并发   | 索引构建加锁；解析缓存按 (mtime, size) 失效，上限 512 条                                                                             |
| 图片服务 | 惰性启动，daemon 线程，`ThreadingHTTPServer`；进程退出即消失                                                                       |
| 未命中  | 返回 `None`，不写日志（避免刷屏）                                                                                               |
| 命中   | `info` 级 `nfo matched <文件名> for <番号>`                                                                              |
| 读失败  | `warning`：`nfo unreadable` / `nfo decode failed` / `nfo has no usable field` / `nfo outside allowed_roots skipped` |

---

## 八、边界（这些不要试图用插件解决）

1. **整理会改写产物**：库开 `write_nfo` 时，「整理」按 Amane 的固定格式重写 nfo（纯文本 plot、  
   `]]>` 被拆开、丢 votes/tagline/originalplot）；`copy_resources` 含 thumb 时重写 `thumb.jpg` 与  
   `fanart.jpg`（fanart 取 thumb）。要保住 MDCx 的产物就关掉这两项，数据库里的数据不受影响。
2. **`content_type` 与马赛克不可改**：条目类型首次确定后不可变，`MediaMetadata` 也没有马赛克字段。  
   nfo 的 tag 里能看出「无码/破解/流出」，但只能作标签参考。
3. **本地图片依赖下载开关**：见「图片链路」。
4. **端口/token 会变**：插件重载或进程重启后图片服务换端口。已入库的图片不受影响（缓存命中不回源），  
   只有重新刮削才用新地址重下。
5. **插件没有写权限**：不碰数据库、不加路由、不加前端界面。手工编辑字段、换图是宿主的 API 能力，  
   插件只能提供「来源」，这两件事要到宿主侧解决（见「十二、与插件无关的相关能力」）。
6. **插件里唯一写死的地址是它自己的图片服务**：固定绑 `127.0.0.1`，端口由 `image_server_port`
   决定（默认 `0` = 系统分配）。它不知道也不关心 Amane 自己监听哪个端口或主机名——那是宿主的部署
   配置，换端口、换机器、上 Docker 都不需要改插件。

---

## 九、调试

1. 看任务日志：`{数据目录}/logs/tasks/task-<id>/task.log`，搜 `amane.plugin.nfo_local`。  
   有 `nfo matched` 就是命中了；没有就是没找到——先确认 `lookup_roots` 是否覆盖该文件所在目录。
2. 手工复现查找（不需要启动 Amane）：

```python
import sys; sys.path.insert(0, "nfo.local")
from locator import NfoLocator
loc = NfoLocator(patterns=["{stem}.nfo"], roots=[r"W:/FC2"], depth=1)
print(loc.find(r"W:/FC2/FC2-1013835/FC2-1013835.mp4", "FC2-1013835"))
```

1. 手工看解析结果：

```python
from nfo_parser import parse_nfo, decode_nfo
from pathlib import Path
p = Path(r"W:/FC2/FC2-1013835/FC2-1013835.nfo")
print(parse_nfo(decode_nfo(p.read_bytes(), ["utf-8-sig", "gb18030"]) or ""))
```

1. 命中但字段不对：先确认是「nfo 里就没有」还是「被清洗掉了」——`parse_nfo` 输出的是清洗后的值，  
   要看原始值就直接读 nfo。

---

## 十、测试

测试放在**仓库根目录的 `tests/`**（与本插件目录平级，不参与打包，说明见 `tests/README.md`）。

```bash
python -m unittest discover -s tests      # 71 项，约 3 秒
```

| 文件                           | 覆盖                                    |
| ---------------------------- | ------------------------------------- |
| `tests/test_nfo_plugin.py`   | 解析（正常/畸形/CDATA/多 CD）、标签清洗、番号归一、定位与索引  |
| `tests/test_images.py`       | 图片发现、CD 兄弟图、临时服务的鉴权与白名单               |
| `tests/test_plugin_smoke.py` | 按 Amane 的加载方式导入插件、实例化、跑 `fetch()` 全链路 |

`tests/_stub/amane/plugin/__init__.py` 是与 `amane.plugin` 同形的桩（字段名与签名照抄，无实现），  
让冒烟测试不需要安装 Amane。改动插件接口时**同步改桩**，否则冒烟测试会失真。

---

## 十一、二次开发指引

| 想做的事                    | 改哪里                                                                 | 注意                                  |
| ----------------------- | ------------------------------------------------------------------- | ----------------------------------- |
| 支持别的刮削器命名（如 JavSP 的图名）  | `images.py` 的 `POSTER_NAMES`/`THUMB_NAMES`/`FANART_NAMES` 与 `_pick` | 保持「带 stem 的优先、通用名兜底」的顺序             |
| 支持别的分集写法（`-part1`、`-A`） | `images.cd_base()` 的正则 + `locator.number_pattern()`                 | 分集规则改动要同时覆盖图片与 nfo 两侧               |
| 新增字段映射                  | `nfo_parser` 加解析 → `NfoData` 加字段 → `plugin._to_metadata` 加赋值        | 同步更新 README 映射表与 `_METADATA_FIELDS` |
| 新增清洗规则                  | `nfo_parser._TECHNICAL_TAGS` / `_EMPTY_TAGS` / `clean_tags`         | 优先做成配置项，别写死                         |
| 换图片服务实现                 | `images.LocalImageServer`                                           | 必须保持：只绑 127.0.0.1、token 校验、文件白名单    |
| 加新配置                    | `config.py`                                                         | 用字符串/布尔/整数，避免 list/dict（表单渲染不稳）     |

**性能红线**：`fetch()` 在事件循环上调用，任何磁盘操作都要 `asyncio.to_thread`；根目录索引不要每次  
重扫（TTL + 锁）；不要在 `locator.py` 里做网络请求。

**已知遗留问题**：

- 简繁标签混用（`个人拍摄` / `個人拍攝`）会被 Amane 当成两个标签，插件不做转换；
- `fuck` 这类源噪声属于 nfo 原文，用「额外过滤的标签」处理；
- 详情页重刮依赖根目录索引，库特别大时首次查找会慢（云盘挂载点可达数十秒）。

---

## 十二、与插件无关的相关能力（宿主侧）

排查「为什么改不了」时先看这里，别往插件里找：


| 想要的能力 | Amane 现状 |
|---|---|
| 改标题/剧情/演员/标签等字段 | 有：`PATCH /api/metadata/{id}`（`WriteMode.MANUAL`），可配合 `PUT /{id}/locks` 锁字段 |
| 裁切/旋转海报 | 有：`POST /api/metadata/{id}/crop-poster`，但**源固定为该条目的 thumb**，按像素框裁并顺时针旋转 |
| 换一张全新的图（上传/粘贴剪贴板） | **没有**：全库没有图片上传端点；`crop-poster` 只能裁现有 thumb |
| 影片字段的编辑界面 | **没有**：前端只有演员编辑对话框（`actor-edit-dialog.tsx`），没有影片编辑对话框 |
| 按 no-thumb 的记录裁海报 | 按钮是禁用的（`detail.cropPoster.noThumb`） |

结论：`crop-poster` 的入参是 `{left, top, right, bottom, rotation}`，图片源由服务端从
`thumb_urls[0]` 取；想「换图再裁」必须先把 `thumb_urls` 换成新地址（`PATCH` 允许写 `poster_urls` /
`thumb_urls`），而新地址需要一个 http 可达的图片来源——这正好是本插件图片服务的用法，但插件本身
不提供写入与 UI。

---

## 十三、变更记录

| 版本 | 变更 |
|---|---|
| 1.0.0 | 首个版本：读 nfo → `MediaMetadata`，字段清洗，按路径/番号定位，只读不写 |
| 1.0.1 | 标题是番号时回退 `originaltitle`（实测 14/14 的 FC2 nfo 都这样）；清洗 AVC1/`无`/片商同名标签；跳过番号形态的 external_id；命中留痕日志 |
| 1.1.0 | 本地图片经临时 http 服务入库；番号锚定正则匹配；根目录号索引（TTL + 锁）；多 CD 多分集定位 |
| 1.1.1 | 剧情按段落截断（`plot_max_chars`）；合并多 CD 兄弟分集图片；丢弃与番号首段同名的标签；`<set>` 兜底排除演员名 |
