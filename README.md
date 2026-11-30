<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/logo-dark.svg">
    <img src="docs/media/logo.svg" alt="RecreateAAA" width="132">
  </picture>
</p>

<h1 align="center">RecreateAAA</h1>

<p align="center">
  <b>Turn a gameplay video into a playable browser game, with your coding agent.</b>
</p>

<p align="center">
  <b>English</b> · <a href="README_zh.md">中文</a>
</p>

<p align="center">
  <a href="https://recreate-aaa.github.io/">Website</a> ·
  <a href="docs/media/recreateaaa-promo.mp4">Promo film</a> ·
  <a href="https://recreate-aaa.github.io/games/elden/">Play the Elden Ring recreation</a>
</p>

<p align="center">
  <a href="docs/media/recreateaaa-promo.mp4"><img src="docs/media/promo.gif" alt="Original vs. recreation, replayed with the same controller input: Elden Ring, GTA VI, NieR:Automata, Assassin's Creed Odyssey" width="820"></a>
  <br>
  <sub>Original on the left, recreation on the right, driven by the same controller input. Click for the full film with sound.</sub>
</p>

Give your agent a link or a video file and say which part. It first does the Video Agent's part: studies the
footage and writes down what the game is, its rules, objects, places and measurements. Then it does Agent Build:
builds the game from that, turn after
turn, until the builder's checked requirements reach the target, replaying its game against the footage as it
goes. A physically based render kit is on by default; Wiki research, Tripo 3D models and Gaussian-splat
reconstruction of the place are options.

Only use footage you own or are licensed to copy: the game is built from it.

## Showcase

Every recreation, beside its original. Elden Ring, NieR:Automata and Black Myth: Wukong play in your browser right
now; the full gallery, with videos, is at [recreate-aaa.github.io](https://recreate-aaa.github.io/).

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

## Why RecreateAAA

| | World models<br><sub>Genie 3, Matrix-Game</sub> | Prompt-to-game agents<br><sub>OpenGame, single-prompt builds</sub> | **RecreateAAA** |
|:--|:-:|:-:|:-:|
| Recreates the game you show it | — | — | ✅ |
| AAA visuals | ✅ | — | ✅ |
| A real game: code, rules and state you keep | — | ✅ | ✅ |
| Driven by the original's own controller input | — | — | ✅ |
| Replayed beside the original, round after round, until it matches | — | — | ✅ |
| Runs in a browser tab, no GPU server | — | ✅ | ✅ |
| Open source | some | ✅ | ✅ |

World models generate frames. Prompt-to-game agents generate a guess. RecreateAAA recreates the game you show it,
and proves it by replaying the original's own input. **Same input. Same game.**

## Features

- **Video in, game out.** A link or a file, and the part you want. What comes back is a three.js browser game you
  can play, with a report of its checks and pictures of the game beside the footage.
- **A written contract before any code.** The Video Agent samples the frames (and, as an option, searches the
  game's wiki) and writes down the rules, objects, places and measurements the build must meet.
- **Built in rounds until it passes.** Agent Build edits the game turn after turn, replaying it against the
  footage as it goes; what does not match yet goes into the next round, until the checked requirements reach the
  target.
- **Replayed with the same input.** When the footage comes with its recorded controller input, the recreation is
  driven by that same input and set beside the original moment by moment, aligned the way evaluation aligns them.
- **AAA-looking scenes.** A physically based render kit with colour grading by default; as options, Tripo 3D models and a
  Gaussian-splat reconstruction of the place from the footage itself.
- **Your own coding agent does it.** Open the folder with the agent you use and ask. The analysis and the build
  are done by that agent, with the pipeline's instructions and tools; nothing starts another agent, and no
  particular agent or sign-in is needed.
- **Every command is yours too.** The skill runs the same commands you can run yourself: init, check, prepare,
  analyze, tool, handoff, build, status, deliver.

## How it works

<p align="center">
  <img src="docs/media/workflow.gif" alt="The workflow: the original game's video and inputs go to the Video Agent and the controller; Agent Build edits the game; Replay runs it with the same inputs; Compare sets it against the original and sends a fix list back, until it passes and the game artifact comes out" width="820">
</p>

1. **Original game.** The footage, and its recorded inputs when it has them.
2. **Video Agent.** Writes the contract: frame sampling, wiki search.
3. **Agent Build.** Edits the game: rule probes, Tripo assets, scene rebuild, colour grading.
4. **Replay.** Runs the game with the same inputs as the footage.
5. **Compare.** Sets it against the original; what does not match goes back to Agent Build as a fix list.
6. **Game artifact.** When it passes: a playable web game.

## Set up

Python 3.11+, [uv](https://docs.astral.sh/uv/), Node.js (with `npm`), ffmpeg on `PATH`, a graphics card for
replays, and the coding agent you already use.

```sh
./setup.sh            # macOS / Linux; add --cv for the CV runtime (detection, depth, reconstruction)
```

```powershell
.\setup.ps1           # Windows; add -Cv for the CV runtime
```

Setup installs the Python environment and the replay browser, lays out three.js where the scripts look for it,
and installs the `recording-to-game` skill into `.claude/skills/` and `.agents/skills/`, where the agents that read
those folders find it; another agent reads `skills/recording-to-game/SKILL.md` directly.

## Use

Open this folder with your coding agent and say what you want, for example "recreate this gameplay video as a
game: <link>". The `recording-to-game` skill takes it from there. Its setup asks which part, whether you have the
original inputs, what you want from it and which options, and writes every answer into one file,
`work/NAME/recreate.toml`. Then your agent writes the contract, builds the game and hands over
`work/NAME/delivery/` with the game, a report of its checks and pictures of the game beside the footage.

The file is yours too: fill it in yourself and the questions are answered, and the same file sets the same
recreation up again. The commands prepare, serve the pipeline's tools and check; none of them starts an agent:

```sh
uv run python -m recreate doctor            # what this machine can do
uv run python -m recreate init demo         # work/demo/recreate.toml: the footage and every option, with defaults
uv run python -m recreate check demo        # what the file and this machine still lack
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
brief = "the chase as a playable level"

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
| Replays against the footage (`replay_tools`) | the builder replays its game with the footage's inputs and sets it beside the footage, where there is a recording to replay; a cinematic source (a trailer, edited footage) gets an empty-input recording so it is replayed too |
| Aligned replays (`align_videos`) | those replays start and run as evaluation's do |
| The graphics card (`search_gpu`) | replays are drawn on the graphics card when there is one |
| Render kit (`render_kit`) | physically based rendering, a PBR material library and look fitting for the builder (`build --no-render-kit` leaves it out) |

| Skill | What it covers |
|---|---|
| `recording-to-game` | The one entry, and the only skill setup installs: setup with the user into `recreate.toml`, the stages from a video or a recording to a checked game, the workflow and its features as context, and the Gaussian-splat reconstruction in depth |
| `video-to-game-understanding` | How to write the contract: `recreate analyze` hands it to your agent in `ANALYZE.md` |
| `builder-progress`, `tripo3d` | The build's progress tool, and Tripo models when that option is on: `recreate build` puts them in the build's workspace |

## Citation

If you use RecreateAAA in your work, please cite the repository:

```bibtex
@misc{zhang2026recreateaaa,
  author       = {Zhang, Weijia and Chen, Runkun and Zhang, Tianyi and Liu, Zeyi and Ma, Tianyi and
                  Chen, Yinting and Cao, Shuheng and Wang, Haoze and Xiao, Yunze and Zhu, Kunlun and
                  Tian, Juanxi and Chi, Wayne},
  title        = {{RecreateAAA}: Turn a Gameplay Video into a Playable Browser Game},
  year         = {2026},
  howpublished = {\url{https://github.com/Recreate-AAA/Recreate-AAA}},
  note         = {Version 0.1.0}
}
```

GitHub's "Cite this repository" button reads the same entry from [`CITATION.cff`](CITATION.cff).

## License

[Apache-2.0](LICENSE). `vendor/three` is three.js (MIT). The games and footage shown belong to their owners.
