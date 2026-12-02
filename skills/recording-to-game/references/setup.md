# Setup: everything decided before anything runs

Setup ends with one file, `recreate.toml` at the root of the checkout, that holds the footage and every choice
about the build, with the user's yes to it recorded by `confirm`. It is the first thing the user sees and the first
thing you show them: `check` prints it as `current`, and you tell them what it says before you ask anything. Nothing is analysed or built before that, and the commands hold to it:
`prepare` refuses while a footage question is unanswered, `analyze` and `build` until every question is answered
and the user's yes covers the file as it is now.

**Who answers.** The user, every question. A question in the file reads `"?"` until their reply answers it; you ask
it, recommend, and write their answer in. You never fill one in yourself: not with the default, not with what
their first message seems to say, not to save a round. When the user tells you to decide, that is their answer:
write your recommendation in and tell them what you chose. Asking means one message with every open question, then
the end of your turn: the next step waits for their reply.

**A file instead of the questions.** A user who hands you a filled `recreate.toml` has answered what it holds: put
it at the root (with `name = "NAME"` at its top), run `check`, and ask only what `unanswered` lists. Their yes
(step 5) is still asked. The same file runs the same recreation again on another machine.

**One recreation at the root.** The file holds one recreation. `init OTHER` starts another: the file it held moves
to `work/ITS_NAME/recreate.toml`, where its commands still read it, and `init ITS_NAME` brings it back. Nothing is
deleted.

Run every command from the repository root as `uv run python -m recreate ...`.

## 1. The machine

`doctor` says what this machine can do. Tell the user in a sentence or two; what is missing is theirs to install or
sign in to, so name the step and wait.

| `doctor` says | What the user does |
|---|---|
| `ffmpeg`, `ffprobe`, `node`, `npm` not on PATH | install FFmpeg and Node.js |
| `three.js`, `browser` | run `setup.sh` (`setup.ps1` on Windows) |
| `Tripo key` | put the key in `TRIPO_API_KEY` or `~/.config/gamedevbench/tripo.env`, only for Tripo models |
| `CV runtime` | run setup with `--cv` (`-Cv` on Windows): camera measurements, depth, the reconstruction |
| `splat trainer`, `graphics card for replays` | only for the reconstruction: [reconstruction-setup](reconstruction-setup.md) |

Step 5's `check` names exactly what the chosen settings still need, each with what to do about it.

## 2. The file

Pick a short name from the footage (letters, digits, dashes), then `init NAME`. It writes `recreate.toml` at the
root with every question at `"?"` and a comment on each; `check` then lists the questions. Write each answer below into the file
as you get it; the file is what runs, not your memory of the conversation.

## 3. The footage

One message (with your tool for asking the user, where you have one), then end your turn.
What the user's first message already answered plainly (a link they gave), write in and do not ask again. Each
answer has its place in `[footage]`:

| Ask | Setting | Notes |
|---|---|---|
| Which footage | `source` | a YouTube, Bilibili or direct video link, or a video file. |
| Which part | `start`, `end` | seconds. 20 seconds to 3 minutes of continuous play builds best; cutscenes in the part become cutscenes in the game |
| Do they have the original inputs | `inputs` | the keys, mouse or gamepad recorded with this footage: a recording folder with `recording.mp4`, `input.jsonl` and `session_metadata.json`, as GameGym records it |

The inputs question has two answers:

- **Yes, here they are.** Write the folder into `inputs`; they are used as they are. The camera, the controls and
  their timing are measured from them instead of read off the pictures, builds are replayed with the same inputs
  against the footage, and the reconstruction becomes possible ([reconstruction](reconstruction.md)).
- **No.** Leave `inputs` empty: the Video Agent reads the inputs from the footage into the contract's
  `input_timeline`, and builds are replayed with those against the footage, with every check a recorded trace gets.
  The replay drifts where the game answers a moment differently from the source (a boss that attacks later).

Then `prepare NAME`: it fetches the part, makes the reference frames and says the title and length it found. Look
at the footage yourself before recommending anything:

    uv run python -m recreate tool NAME sample_frames '{"video": "video-0001", "start_seconds": 0, "end_seconds": END, "count": 6, "height": 360}'

## 4. The options

Ask once, in one message with your recommendation for this footage on each, then end your turn; write the answers
into `[options]`. Every row below is a question, also the ones whose answer you expect to be no. The reconstruction
is not asked when the user has no original inputs: it needs them. What is on by default is not a question;
[workflow](workflow.md#features) lists it.

| Option | Setting | What it adds | What it costs or needs |
|---|---|---|---|
| Wiki research | `wiki`, `game_name` | the game's documented rules, numbers and maps in the contract | network access; a longer analysis |
| Tripo models | `tripo` | characters, weapons, vehicles and props as textured 3D models with preset animations | Tripo credits (tens per model); a Tripo key |
| Gaussian splat reconstruction | `gaussian_splat_reconstruct = "first"` or `"third"` | the place itself, as Gaussian splats made from the footage | **GPU-heavy.** An NVIDIA (CUDA) card to train the splats and follow what moves, on this machine or one reached over SSH: 24 GB (RTX 3090, 4090, 5090) is recommended and covers clips up to three minutes at 720p; 16 GB (RTX 4080, 5080) covers about a minute; long 1080p clips want a 40 GB server card (A100, H100). A graphics card on this machine for every replay (in software a replay takes an hour instead of minutes); the game it makes wants a graphics card to play smoothly too. Also the original inputs, the CV runtime and a splat trainer; half an hour before the first turn |
| Strict completion | `review` | fresh reviewers decide when the build is complete instead of your own record. Before the build, subagents of yours mark the requirements the footage cannot show, which leaves them out (the contract audit); then the build is replayed beside the footage, and subagents that never saw your notes read every comparison sheet and grade every requirement | your tokens for the audit's subagents once and for each review's (a scene critic and three graders); a review takes tens of minutes |
| How complete | `target` | the share of requirements that must pass for the build to count as complete | default 100 |

Recommend from what you saw: a named game with documented rules wants Wiki research; people, weapons or vehicles
close to the camera want Tripo models; a recording with inputs in first or third person wants the reconstruction.
Say what each chosen option will cost before the user agrees to it; for the reconstruction, say first that it is
GPU-heavy and what it needs of the graphics card.

## 5. Ready, and the user's yes

`check NAME` reads the file and the machine together, and its `next` is the one thing to do. `unanswered` are
questions still open: ask them. `problems` are settings to fix in the file; `machine` is what the user still has to
install for these settings. Go round until it says `"ready": true`.

Then show the user `current` in a few lines, say what it costs (a recreation takes hours of your work, so their
tokens, and Tripo credits with that option), ask for their go-ahead and end your turn. On their yes:

    uv run python -m recreate confirm NAME

`confirm` records that yes for the file as it is; run it for no other reason. A change of mind goes into the file
first, and a file changed after `confirm` needs the user's yes again before `analyze` or `build` start.

Then [run it](running.md).
