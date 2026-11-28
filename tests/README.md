# tests —— 仓库级的公共测试，不是插件

这个目录**不是一个插件**，不会被 Amane 加载，也不会打进任何插件的 zip。它只是给仓库里所有插件
共用的测试代码。

## 里面有什么

```text
tests/
├── _stub/amane/            # 与 amane.plugin 同形的桩：只有类型与签名，没有实现
│   ├── __init__.py
│   └── plugin/__init__.py
├── test_nfo_plugin.py      # nfo.local：解析、标签清洗、番号归一、定位与索引
├── test_images.py          # nfo.local：图片发现、CD 兄弟图、临时图片服务
├── test_plugin_smoke.py    # nfo.local：按宿主方式加载插件并跑完整 fetch()
└── test_nas_playback.py    # nas.local：字幕发现与转换、probe / resolve / subtitle 全链路
```

## 为什么要有桩

Amane 的插件依赖 `pydantic` 与宿主提供的 `amane.plugin` 类型。仓库里没有宿主源码，所以
`tests/_stub/` 按 `amane/plugin/__init__.py` 抄了一份同形的类型（字段名、签名一致，方法体为空）。
这样测试可以在任何装了 `pydantic` 的 Python 上跑，不需要 Amane、不需要它的第三方依赖。

桩覆盖两类能力：`FilmSourcePlugin`（影片刮削）与 `PlaybackPlugin`（播放源，含
`PlaybackOffer` / `PlaybackQuery` / `FilePlaybackTarget` / `SubtitleTrack`）。
`key` 与轨道 id 的路径字符集校验也照抄了宿主，写错会在测试期就炸，而不是装到真机上才发现。

**宿主升级时要同步改桩**：字段名或签名变了而桩没改，冒烟测试会一直「通过」，但真机上会炸。

## 怎么跑

```bash
python -m unittest discover -s tests
```

需要 Python 3.13+ 与 `pydantic`（2.x）。当前共 87 项，约 3 秒。

## 新增插件时怎么放测试

- 测试文件命名 `test_<插件 ID>.py`，放在本目录（仓库级公共测试）；
- 只属于某个插件、又不想被共用的临时脚本，放插件目录内的 `tests/`，打包时排除即可；
- 测试里通过 `sys.path.insert(0, "<插件 ID>")` 载入插件模块，不要用 `pip install`。

## 打包边界

插件的 zip 只包含 `<插件 ID>/*.py` 与 `<插件 ID>/README.md`，不包含本目录、不包含 `__pycache__`
与历史 zip。这条规则写在根 README 的「发布新版本」里。
