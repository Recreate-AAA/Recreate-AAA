# GameGym

GameGym is a Python package and command-line toolkit for recording and comparing
Godot or browser games. Its primary evaluator is a VLM threshold judge that
compares a candidate browser session with a ground-truth session. Deterministic
visual metrics are also available as a secondary evaluation layer.

Research datasets, reference games, development-agent workflows, and experiment
drivers are intentionally kept outside `main`. The pre-cleanup research state is
preserved on the `experiments` branch.

## Install

GameGym requires Python 3.11+, UV, FFmpeg/FFprobe, and Chromium through
Playwright. Godot 4.7.1+ and matching Web export templates are required only for
Godot export and recording.

```bash
uv sync
uv run playwright install chromium
uv run gamegym browser-doctor
```

## Threshold video evaluation

Threshold evaluation is the only VLM judging mode and is the default. It returns
independent visual, semantic, gameplay, and aggregate boolean verdicts in
`output.json`. GameGym validates that output and writes a `result.json` wrapper.

```bash
uv run gamegym rate-vid-sessionless \
  --path /path/to/candidate-session \
  --gt-path /path/to/reference-session \
  --context /path/to/game-description.md \
  --model MODEL \
  --thinking-depth medium \
  --output-dir /path/to/evaluations
```

Both paths must identify complete `gamegym.browser.session.v1` sessions, or a
supported video inside such a session. Input traces are used to construct the
screenshot buckets but are not exposed to the judge. Deterministic metrics are
likewise hidden during judging and written into the completed evaluation
directory afterward. Use `--clean` to remove screenshot buckets after judging.

`judge` is a shorter alias for `rate-vid-sessionless`. Pass `--schema PATH` to
use a custom evaluation schema directory or its `schema.json` manifest:

```text
schema.json
prompt.md
output.schema.json
```

The manifest uses `"version": "gamegym.evaluation_schema.v1"`. `prompt.md`
contains the instructions and rubric; `output.schema.json` defines the response
format. Without `--schema`, GameGym uses its packaged `threshold-default`
schema.

Every completed judge invocation writes:

```json
{
  "success": true,
  "result": {"...": "validated output"},
  "auto_visual_metrics": {"...": "deterministic metrics"},
  "errors": []
}
```

`success` reports format validity. Parseable but invalid output is preserved in
`result` with validation details in `errors`; missing or non-JSON output uses a
null `result`. `auto_visual_metrics` is generated deterministically and is not
included in output-schema validation or exposed to the LLM judge.

The same operation is available from Python:

```python
from gamegym import run_judge

result = run_judge(
    "/path/to/candidate-session",
    "/path/to/reference-session",
    context_paths=["/path/to/context.md"],
    model="MODEL",
    thinking_depth="medium",
)
```

`run_judge` returns the parsed `result.json` dictionary. The longer
`eval_and_rate_game_with_gt_video_sessionless` compatibility function remains
available when the generated evaluation-directory path is needed.

## Recording and replay

```bash
uv run gamegym record-project --project /path/to/godot-project --duration 30
uv run gamegym replay-record-project \
  --project /path/to/godot-project \
  --replay-source /path/to/source-session

uv run gamegym record-url --url http://127.0.0.1:8000/game --duration 30
uv run gamegym replay-record-url \
  --url http://127.0.0.1:8000/game \
  --replay-source /path/to/source-session
```

Recording produces a complete browser-session directory containing
`recording.webm`, `input.jsonl`, `frame_timestamps.jsonl`,
`session_metadata.json`, and `browser.log`.

Export an arbitrary Godot project without recording it:

```bash
uv run gamegym export-web \
  --project /path/to/godot-project \
  --output /path/to/web-build
```

The equivalent Python APIs are exported from `gamegym`, including
`RecordingOptions`, `ReplayRecordingOptions`, `record_project`, `record_url`,
`replay_record_project`, `replay_record_url`, and `export_project_web`.

## Deterministic visual metrics

The composable metric API remains available through `gamegym` and `evaluation`:

```python
from gamegym import evaluate_visual_sequences

report = evaluate_visual_sequences("candidate_frames", "reference_frames")
```

For video files or browser-session directories:

```bash
uv run python -m evaluation.video candidate.webm reference.webm --frames 80
```

Available methods include full-frame, foreground, motion, motion trajectory,
color histogram, flow histogram, perceptual hash, and SSIM similarity.
