<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/logo-dark.svg">
    <img src="docs/media/logo.svg" alt="RecreateAAA" width="132">
  </picture>
</p>

<h1 align="center">RecreateAAA</h1>

<p align="center">
  <b>用你自己的编码 agent，把一段游戏视频变成能玩的浏览器游戏。</b>
</p>

<p align="center">
  <a href="README.md">English</a> · <b>中文</b>
</p>

<p align="center">
  <a href="https://recreate-aaa.github.io/">网站</a> ·
  <a href="docs/media/recreateaaa-promo.mp4">宣传片</a> ·
  <a href="https://recreate-aaa.github.io/games/elden/">试玩艾尔登法环复刻版</a>
</p>

<p align="center">
  <a href="docs/media/recreateaaa-promo.mp4"><img src="docs/media/promo-poster.jpg" alt="宣传片：艾尔登法环原作与复刻版并排，用同一份手柄输入回放" width="820"></a>
  <br>
  <sub>宣传片（41 秒，有声音），点击播放。</sub>
</p>

给你的 agent 一个链接或一个视频文件，说清要哪一段。它先做 Video Agent 的部分：研究这段画面，把游戏是什么写下来，
包括规则、物体、场景和尺寸。然后做 Agent Build：照着写下来的内容一轮一轮地做游戏，边做边拿游戏和原片回放对照，
直到它检查过的要求达到目标。基于物理的渲染套件默认开启；Wiki 资料研究、Tripo 3D 模型、用高斯泼溅重建场景是可选项。

只用你拥有或有权复制的素材：游戏是照着它做出来的。

## 功能

- **视频进，游戏出。** 一个链接或一个文件，加上你要的那一段。拿回来的是能玩的 three.js 浏览器游戏，附带一份检查报告，
  以及游戏和原片并排的截图。
- **先写合同，再写代码。** Video Agent 抽帧研究画面（可选再查游戏的 Wiki），把构建必须做到的规则、物体、场景和尺寸写下来。
- **一轮一轮做，直到达标。** Agent Build 一轮接一轮地改游戏，边改边拿游戏和原片回放对照；还没对上的留到下一轮，
  直到检查过的要求达到目标。
- **用同一份输入回放。** 素材带着录下来的手柄输入时，复刻版由同一份输入驱动，和原作逐个时刻并排对照，
  对齐方式和评测一致。
- **3A 观感的场景。** 默认开启带调色的物理渲染套件；可选 Tripo 3D 模型，以及直接从素材里用高斯泼溅重建场景。
- **由你自己的编码 agent 来做。** 用你平时用的 agent 打开这个文件夹，直接提要求。分析和构建都由这个 agent
  用 pipeline 的说明和工具完成；不会另起别的 agent，也不需要特定的 agent 或登录。
- **每条命令你也能用。** skill 运行的命令你自己也能运行：init、check、prepare、analyze、tool、handoff、build、status、deliver。

## 工作原理

<p align="center">
  <img src="docs/media/workflow.gif" alt="工作流程：原作的视频和输入交给 Video Agent 和控制器；Agent Build 修改游戏；Replay 用同一份输入运行它；Compare 和原作对照，把修改清单发回去，直到通过、产出游戏" width="820">
</p>

1. **原作。** 素材，以及有的话一并录下的输入。
2. **Video Agent。** 写合同：抽帧、查 Wiki。
3. **Agent Build。** 修改游戏：规则探测、Tripo 资产、重建场景、调色。
4. **Replay。** 用和素材相同的输入运行游戏。
5. **Compare。** 和原作对照；没对上的作为修改清单发回给 Agent Build。
6. **游戏产物。** 通过之后：一个能玩的网页游戏。

## 已经做出来的

网站上把每个复刻版和原作并排展示：艾尔登法环（承诺之王拉塔恩）、GTA VI、尼尔：机械纪元、刺客信条：奥德赛、
黑神话：悟空、只狼、街头霸王 6、蔚蓝、植物大战僵尸。其中艾尔登法环、尼尔：机械纪元、黑神话：悟空可以在浏览器里玩：
[recreate-aaa.github.io](https://recreate-aaa.github.io/)。

## 安装

需要 Python 3.11+、[uv](https://docs.astral.sh/uv/)、Node.js（带 `npm`）、`PATH` 上的 ffmpeg、一块用于回放的显卡，
以及你已经在用的编码 agent。

```sh
./setup.sh            # macOS / Linux；加 --cv 安装 CV 运行环境（检测、深度、重建）
```

```powershell
.\setup.ps1           # Windows；加 -Cv 安装 CV 运行环境
```

setup 会安装 Python 环境和回放用的浏览器，把 three.js 放到脚本会去找的位置，并把 `recording-to-game` skill
装进 `.claude/skills/` 和 `.agents/skills/`，读这两个文件夹的 agent 会在那里找到它；其他 agent 直接读
`skills/recording-to-game/SKILL.md`。

## 使用

用你的编码 agent 打开这个文件夹，说你想要什么，比如“把这段游戏视频复刻成一个游戏：<链接>”。接下来交给
`recording-to-game` skill。它的 setup 会问你要哪一段、有没有原始输入、想要什么、开哪些选项，并把每个回答写进同一个文件
`work/NAME/recreate.toml`。然后你的 agent 写合同、做游戏，交付 `work/NAME/delivery/`：游戏本身、检查报告，
以及游戏和原片并排的截图。

这个文件你也可以自己填：填好了，问题就都答完了；同一个文件还能把同一个复刻重新准备一遍。命令负责准备、提供 pipeline
的工具和做检查，没有一条会启动 agent：

```sh
uv run python -m recreate doctor            # 这台机器能做什么
uv run python -m recreate init demo         # work/demo/recreate.toml：素材和所有选项，带默认值
uv run python -m recreate check demo        # 这个文件和这台机器还缺什么
uv run python -m recreate prepare demo      # 截取那一段，抽参考帧
uv run python -m recreate analyze demo      # 准备分析：work/demo/ANALYZE.md 说明怎么写合同
uv run python -m recreate tool demo         # pipeline 的工具做成的命令：素材、进度、回放、Tripo
uv run python -m recreate handoff demo      # 合同的完成检查
uv run python -m recreate build demo        # 准备构建：work/demo/BUILD.md 说明怎么做游戏
uv run python -m recreate status demo       # 合同还欠什么，或者构建做到哪了
uv run python -m recreate deliver demo      # 检查，然后生成 work/demo/delivery/
```

```toml
[footage]
source = "https://www.youtube.com/watch?v=..."
start = 10
end = 70
inputs = ""            # 有原始输入时，填录像文件夹
brief = "the chase as a playable level"

[options]
wiki = true            # 把游戏有文档记载的规则、数值和地图写进合同
game_name = "..."
tripo = true           # 给角色、武器、载具和道具做 3D 模型
```

不选任何选项时，就是基准 pipeline 的默认跑法：它的合同、构建说明、工具和检查都不变，只是在基准会另起一个 agent 的地方，
换成你的 agent；另外加上几样不花额外成本、只有好处的功能。下面这些都默认开启，不用选：

| 功能 | 作用 |
|---|---|
| Video Agent 的部分 | 你的 agent 用 pipeline 的素材工具研究画面，写出合同：GAMEPLAY.md 等说明文档，以及 game_design.json；由 pipeline 自己的检查判断合同是否完成 |
| Agent Build | 你的 agent 在 pipeline 准备好的工作区里，按它的构建说明、用它的工具做游戏，直到检查过的要求达到目标，默认 100%（文件里的 `target`） |
| 和原片回放对照（`replay_tools`） | 有录像可回放时，builder 用素材的输入回放自己的游戏，并和原片并排；影片类素材（预告片、剪辑过的视频）会得到一段空输入录像，同样能回放对照 |
| 对齐回放（`align_videos`） | 这些回放的开始和运行方式和评测一致 |
| 显卡回放（`search_gpu`） | 有显卡时，回放用显卡绘制 |
| 渲染套件（`render_kit`） | 给 builder 的物理渲染、PBR 材质库和对照原片自动调画面（`build --no-render-kit` 可以关掉） |

| Skill | 内容 |
|---|---|
| `recording-to-game` | 唯一的入口，也是 setup 唯一安装的 skill：和用户一起完成 setup 并写入 `recreate.toml`，从视频或录像到检查通过的游戏的各个阶段，作为背景的整个流程和功能说明，以及高斯泼溅重建的详细内容 |
| `video-to-game-understanding` | 怎么写合同：`recreate analyze` 通过 `ANALYZE.md` 交给你的 agent |
| `builder-progress`、`tripo3d` | 构建的进度工具，以及开了该选项时的 Tripo 模型：`recreate build` 把它们放进构建的工作区 |

## 代码从哪来

pipeline 在基准的仓库 gamedev-bench-builder 里开发。`tools/sync_from_bench.py` 从那里的某个提交取出构建 pipeline
（视频项目，Video Agent 的输入包、工具和合同，Agent Build 的工作区、说明和工具，重建，以及每个工作流功能），
基准的其余部分不带过来：网页界面、评测、实验管理，以及启动基准自己 agent 的 harness（acpx 和其他 harness 插件、
Video Agent 的 runner、构建作业）。pipeline 里用到评测或 harness 的名字时，会写一个同名的替身，一调用就报错。
`upstream.json` 记录了提交和每个文件。要改这些文件，先在上游改，再重新同步；README、setup、`tools/`、`vendor/`、
`recreate/` 和 `recording-to-game` skill 属于本仓库。

```sh
uv run python tools/sync_from_bench.py ../gamedev-bench-builder --ref main --check
```

`third_party/gamegym` 是回放后端；`vendor/three` 是 three.js 0.185.1（MIT）。`docs/media/` 里是上面用到的 logo、
宣传片和流程图。
