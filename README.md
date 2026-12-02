<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/logo-dark.svg">
    <img src="docs/media/logo.svg" alt="Recreate-AAA" width="132">
  </picture>
</p>

<h1 align="center">Recreate-AAA</h1>

<p align="center">
  <b>Turn a gameplay video into a playable browser game, with your coding agent.</b>
</p>

<p align="center">
  <b>English</b> · <a href="README_zh.md">中文</a>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="#showcase">Showcase</a> ·
  <a href="#why-recreateaaa">Why Recreate-AAA</a> ·
  <a href="#recording-2-game">Recording 2 Game</a> ·
  <a href="#use">Use</a> ·
  <a href="#citation">Citation</a> ·
  <a href="https://recreate-aaa.github.io/">Website</a> ·
  <a href="https://recreate-aaa.github.io/games/elden/">▶ Play Elden Ring</a>
</p>

<p align="center">
  <a href="docs/media/recreateaaa-promo.mp4"><img src="docs/media/promo.gif" alt="Original vs. recreation, replayed with the same controller input: Elden Ring, GTA VI, NieR:Automata, Assassin's Creed Odyssey" width="820"></a>
  <br>
  <sub>Original on the left, recreation on the right, driven by the same controller input. Click for the full film with sound.</sub>
</p>

## Install

Tell your coding agent (Claude Code, Codex, Cursor, Gemini CLI, …):

```text
Install Recreate-AAA by following https://raw.githubusercontent.com/Recreate-AAA/Recreate-AAA/main/INSTALL.md
```

Then, in any folder: `recreate this gameplay video as a game: <link>`. With Claude Code or Codex, start it in the
Recreate-AAA folder with `CLAUDE.md` as its system prompt first:

```sh
claude --system-prompt-file ".\CLAUDE.md"                        # Claude Code
codex -c model_instructions_file="$HOME/Recreate-AAA/CLAUDE.md"   # Codex
```

<sub>The agent checks the machine, clones Recreate-AAA to `~/Recreate-AAA`, runs setup and installs the
`recording-to-game` skill for every coding agent on it.</sub>

## Showcase

| Game | Original | Recreation |
|:--|:-:|:-:|
| **Elden Ring**<br><sub>Radahn, the DLC's final boss.</sub><br>[▶ Play it](https://recreate-aaa.github.io/games/elden/) | <img src="https://recreate-aaa.github.io/media/figures/elden-original.webp" alt="Elden Ring, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/elden-recreation.webp" alt="Elden Ring, recreation" width="300"> |
| **GTA VI**<br><sub>A getaway shootout, police on its tail.</sub> | <img src="https://recreate-aaa.github.io/media/figures/gta-original.webp" alt="GTA VI, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/gta-recreation.webp" alt="GTA VI, recreation" width="300"> |
| **NieR:Automata**<br><sub>2B and 9S against the Amusement Park Goliath Tank.</sub><br>[▶ Play it](https://recreate-aaa.github.io/games/nier/) | <img src="https://recreate-aaa.github.io/media/figures/nier-original.webp" alt="NieR:Automata, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/nier-recreation.webp" alt="NieR:Automata, recreation" width="300"> |
| **Assassin's Creed Odyssey**<br><sub>Scouting with the eagle Ikaros, then climbing on foot.</sub> | <img src="https://recreate-aaa.github.io/media/figures/odyssey-original.webp" alt="Assassin's Creed Odyssey, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/odyssey-recreation.webp" alt="Assassin's Creed Odyssey, recreation" width="300"> |
| **Black Myth: Wukong**<br><sub>The fight with Kang-Jin Loong on the ice.</sub><br>[▶ Play it](https://recreate-aaa.github.io/games/wukong/) | <img src="https://recreate-aaa.github.io/media/figures/wukong-original.webp" alt="Black Myth: Wukong, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/wukong-recreation.webp" alt="Black Myth: Wukong, recreation" width="300"> |
| **Sekiro**<br><sub>From the Dilapidated Temple out to the Ashina Outskirts.</sub> | <img src="https://recreate-aaa.github.io/media/figures/sekiro-original.webp" alt="Sekiro, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/sekiro-recreation.webp" alt="Sekiro, recreation" width="300"> |
| **Street Fighter 6**<br><sub>Same keys, same Hadoken.</sub> | <img src="https://recreate-aaa.github.io/media/figures/hero-sf6-original.webp" alt="Street Fighter 6, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/hero-sf6-recreation.webp" alt="Street Fighter 6, recreation" width="300"> |
| **Cyberpunk 2077**<br><sub>Same inputs for 6 minutes.</sub> | <img src="https://recreate-aaa.github.io/media/figures/cyberpunk-original.webp" alt="Cyberpunk 2077, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/cyberpunk-recreation.webp" alt="Cyberpunk 2077, recreation" width="300"> |
| **Celeste**<br><sub>Chapter 1, rebuilt in 2 h 21 min.</sub> | <img src="https://recreate-aaa.github.io/media/figures/hero-celeste-original.webp" alt="Celeste, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/hero-celeste-recreation.webp" alt="Celeste, recreation" width="300"> |
| **Plants vs. Zombies**<br><sub>Pool level 3-7: the same plantings at the same moments.</sub> | <img src="https://recreate-aaa.github.io/media/figures/pvz-original.webp" alt="Plants vs. Zombies, original" width="300"> | <img src="https://recreate-aaa.github.io/media/figures/pvz-recreation.webp" alt="Plants vs. Zombies, recreation" width="300"> |

## Why Recreate-AAA

| | World models<br><sub>Genie 3, Matrix-Game</sub> | Prompt-to-game agents<br><sub>OpenGame, single-prompt builds</sub> | **Recreate-AAA** |
|:--|:-:|:-:|:-:|
| Recreates the game you show it | — | — | ✅ |
| AAA visuals | ✅ | — | ✅ |
| A real game: code, rules and state you keep | — | ✅ | ✅ |
| Driven by the original's own controller input | — | — | ✅ |
| Replayed beside the original, round after round, until it matches | — | — | ✅ |
| Runs in a browser tab, no GPU server | — | ✅ | ✅ |
| Open source | some | ✅ | ✅ |

World models generate frames. Prompt-to-game agents generate a guess. Recreate-AAA recreates the game you show it,
and proves it by replaying the original's own input. **Same input. Same game.**

## Recording 2 Game

The method behind Recreate-AAA: a gameplay recording goes in, a game that replays like it comes out.

<p align="center">
  <img src="docs/media/workflow.gif" alt="The workflow: the original game's video and inputs go to the Video Agent and the controller; Agent Build edits the game; Replay runs it with the same inputs; Compare sets it against the original and sends a fix list back, until it passes and the game artifact comes out" width="820">
</p>

1. **Original game.** The footage, and its recorded inputs when it has them.
2. **Video Agent.** Writes the contract: frame sampling, wiki search.
3. **Agent Build.** Edits the game: rule probes, Tripo assets, scene rebuild, colour grading.
4. **Replay.** Runs the game with the same inputs as the footage.
5. **Compare.** Sets it against the original; what does not match goes back to Agent Build as a fix list.
6. **Game artifact.** When it passes: a playable web game.

Your own coding agent does every step, with the pipeline's instructions and tools; nothing starts another agent.
A physically based render kit is on by default; Wiki research, Tripo 3D models and a Gaussian-splat reconstruction
of the place are options. The reconstruction is GPU-heavy: training needs an NVIDIA (CUDA) card, on this machine or
one over SSH. 24 GB (RTX 3090, 4090, 5090) is recommended and covers clips up to three minutes at 720p;
16 GB (RTX 4080, 5080) covers about a minute. Replaying and playing the place it makes need a graphics card too.

## Use

In any folder, tell your coding agent what you want, for example `recreate this gameplay video as a game: <link>`.
The `recording-to-game` skill takes it from there. Its setup asks which part, whether you have the original inputs
and which options (the goal is not asked: the part is recreated as the original game), and writes every answer into one file at the root of the checkout,
`recreate.toml`; your agent shows you that file first and starts only after your yes to it. Then your agent writes
the contract, builds the game and hands over `work/NAME/delivery/` with the game, a report of its
checks and pictures of the game beside the footage.

<details>
<summary>Commands, settings and skills</summary>

The file is yours too: fill it in yourself and the questions are answered, and the same file sets the same
recreation up again. The commands prepare, serve the pipeline's tools and check; none of them starts an agent:

```sh
uv run python -m recreate doctor            # what this machine can do
uv run python -m recreate init demo         # recreate.toml at the root: every question, unanswered ("?")
uv run python -m recreate check             # the current settings, what is unanswered, what this machine lacks
uv run python -m recreate confirm demo      # your yes to the file: analyze and build start only after it
uv run python -m recreate prepare demo      # fetch the part, sample the reference frames
uv run python -m recreate analyze demo      # set the analysis up: work/demo/ANALYZE.md says how to write the contract
uv run python -m recreate tool demo         # the pipeline's tools as commands: footage, progress, replays, Tripo
uv run python -m recreate handoff demo      # the contract's completion check
uv run python -m recreate build demo        # set the build up: work/demo/BUILD.md says how to build the game
uv run python -m recreate status demo       # what the contract still owes, or how far the build has come
uv run python -m recreate deliver demo      # checks, then work/demo/delivery/
```

```toml
[footage]
source = "https://www.youtube.com/watch?v=..."
start = 10
end = 70
inputs = ""            # a recording folder with the original inputs, when you have them

[options]
wiki = true            # the game's documented rules, numbers and maps in the contract
game_name = "..."
tripo = true           # 3D models for characters, weapons, vehicles and props
```

With no options this is the benchmark pipeline's default: its contract, its build instructions, its tools and
its checks, with your agent where the benchmark starts one of its own, plus what costs nothing and only helps.
All of this is on without asking:

| Feature | What it does |
|---|---|
| The Video Agent's part | your agent studies the footage with the pipeline's footage tools and writes the contract: GAMEPLAY.md and the other notes, and game_design.json; the pipeline's own check says when it is complete |
| Agent Build | your agent builds in the workspace the pipeline prepares, with its build instructions and tools, until the requirements it has checked reach the target, 100% (`target` in the file) |
| Replays against the footage (`replay_tools`) | the builder replays its game with the footage's inputs and sets it beside the footage: the recorded inputs, the inputs the Video Agent read from the footage when there are none, or an empty trace for a cinematic source (a trailer, edited footage) |
| Aligned replays (`align_videos`) | those replays start and run as evaluation's do |
| The graphics card (`search_gpu`) | replays are drawn on the graphics card when there is one |
| Render kit (`render_kit`) | physically based rendering, a PBR material library and look fitting for the builder (`build --no-render-kit` leaves it out) |

| Skill | What it covers |
|---|---|
| `recording-to-game` | The one entry, and the only skill setup installs: setup with the user into `recreate.toml`, the stages from a video or a recording to a checked game, the workflow and its features as context, and the Gaussian-splat reconstruction in depth |
| `video-to-game-understanding` | How to write the contract: `recreate analyze` hands it to your agent in `ANALYZE.md` |
| `builder-progress`, `tripo3d` | The build's progress tool, and Tripo models when that option is on: `recreate build` puts them in the build's workspace |

</details>

## Citation

If you use Recreate-AAA in your work, please cite the repository:

Weijia Zhang\*, Runkun Chen\*, Wayne Chi\*, Tianyi Zhang, Zeyi Liu, Tianyi Ma, Yinting Chen, Shuheng Cao, Haozhe Wang,
Kunlun Zhu, Hongyi Du, Ruiqi Chen, Seth Karten, Junbo Zou, Xuan Zhang, Yunze Xiao, Weihao Xuan, Juanxi Tian

<sub>\* Co-lead</sub>

```bibtex
@misc{zhang2026recreateaaa,
  author       = {Zhang, Weijia and Chen, Runkun and Chi, Wayne and Zhang, Tianyi and Liu, Zeyi and
                  Ma, Tianyi and Chen, Yinting and Cao, Shuheng and Wang, Haozhe and Zhu, Kunlun and
                  Du, Hongyi and Chen, Ruiqi and Karten, Seth and Zou, Junbo and Zhang, Xuan and
                  Xiao, Yunze and Xuan, Weihao and Tian, Juanxi},
  title        = {{Recreate-AAA}: Turn a Gameplay Video into a Playable Browser Game},
  year         = {2026},
  howpublished = {\url{https://github.com/Recreate-AAA/Recreate-AAA}},
  note         = {Version 0.1.0}
}
```

GitHub's "Cite this repository" button reads the same entry from [`CITATION.cff`](CITATION.cff).

## License

[Apache-2.0](LICENSE). `vendor/three` is three.js (MIT). The games and footage shown belong to their owners.

## Disclaimer

- Recreate-AAA is a non-commercial research project. All datasets are collected from open-source datasets or online videos. All games and footage belong to their owners.
- Only the agent workflow/skill is open-source. We aren’t open-sourcing or claiming anyone’s game IP.
- There is no decompilation. Zero original game files, source code, or ripped assets are used. Agent writes Three.js from scratch purely by observing video frames.
