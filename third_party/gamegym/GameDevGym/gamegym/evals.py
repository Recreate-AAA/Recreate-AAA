from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Sequence

from .agents import AgentBackend, CodexAgentBackend
from .browser import SESSION_SCHEMA
from .config import GameGymConfig
from .evaluation_schema import (
    EvaluationSchema,
    load_evaluation_schema,
    validate_judge_output,
)
from .footage import export_evaluation_buckets


class RecordingResolver:
    def __init__(self, config: GameGymConfig):
        self.config = config

    def resolve(self, path: str | Path, name: str | None = None) -> tuple[Path, Path]:
        del name
        video_path = Path(path).expanduser().resolve()
        if not video_path.exists():
            raise FileNotFoundError(f"Recording does not exist: {video_path}")
        supported = {".webm", ".mp4", ".mov", ".mkv"}
        if video_path.is_dir():
            candidates = [
                item
                for item in video_path.iterdir()
                if item.is_file() and item.suffix.lower() in supported
            ]
            if len(candidates) != 1:
                raise ValueError(
                    f"Path {video_path} does not contain exactly one supported video file"
                )
            video_path = candidates[0]
        elif video_path.suffix.lower() not in supported:
            raise ValueError("File must be in WebM, MP4, MOV, or MKV format")

        session_dir = video_path.parent
        trajectory_path = session_dir / "input.jsonl"
        metadata_path = session_dir / "session_metadata.json"
        if not trajectory_path.is_file():
            raise FileNotFoundError(f"Browser input trace does not exist: {trajectory_path}")
        if not metadata_path.is_file():
            raise FileNotFoundError(f"Browser session metadata does not exist: {metadata_path}")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata.get("schema") != SESSION_SCHEMA:
            raise ValueError(
                f"Unsupported recording schema {metadata.get('schema')!r}; "
                f"expected {SESSION_SCHEMA!r}"
            )
        if metadata.get("status") != "complete":
            raise ValueError(
                f"Recording session is not complete: status={metadata.get('status')!r}"
            )
        return video_path, trajectory_path


class EvaluationDataBuilder:
    def __init__(self, config: GameGymConfig):
        self.config = config

    def build(
        self,
        name: str,
        path: str | Path | None,
        eval_dir: Path,
        buckets_dir: Path,
        task_dir: Path,
        source_repo_dir: Path,
        trajectory_path: str | Path | None,
        video_only: bool = False,
        copy_source_repo: bool = False,
        logfile: str | Path | None = None,
        trajectory_filename: str = "trajectory.jsonl",
        prompt_on_existing: bool = True,
        runtime: str = "godot",
        expose_input_trace: bool = False,
    ) -> None:
        """Build screenshot buckets; legacy run arguments are retained for API compatibility."""
        del name, task_dir, source_repo_dir, video_only, runtime
        if copy_source_repo:
            raise ValueError("Copying development source into evaluations is no longer supported")
        if eval_dir.is_dir() and prompt_on_existing:
            raise FileExistsError(f"Evaluation directory already exists: {eval_dir}")
        eval_dir.mkdir(parents=True, exist_ok=True)
        if path is None or trajectory_path is None:
            raise ValueError("Video and browser input trace paths are required")
        if buckets_dir.is_dir():
            shutil.rmtree(buckets_dir)
        metadata_path = Path(trajectory_path).parent / "session_metadata.json"
        export_evaluation_buckets(
            video_path=Path(path),
            input_path=Path(trajectory_path),
            metadata_path=metadata_path,
            output_root=buckets_dir,
            bucket_length_seconds=60,
            screenshot_interval_seconds=0.2,
            trim_start_seconds=1,
            trim_end_seconds=1,
            window_before=0.5,
            window_after=0.5,
            expose_input_trace=expose_input_trace,
        )
        if expose_input_trace:
            shutil.copyfile(trajectory_path, eval_dir / trajectory_filename)
        if logfile is not None and Path(logfile).is_file():
            shutil.copyfile(logfile, eval_dir / "runtime.log")


def _codex_report_command(
    config: GameGymConfig,
    eval_dir: Path,
    prompt: str,
    *,
    model: str | None = None,
    thinking_depth: str | None = None,
) -> list[str]:
    command = [
        "codex",
        "exec",
        "--model",
        model or config.model_name,
        "--json",
        "--skip-git-repo-check",
        "--yolo",
        "-C",
        str(eval_dir),
    ]
    if thinking_depth:
        command.extend(["-c", f"model_reasoning_effort={thinking_depth}"])
    command.append(prompt)
    return command


def _create_timestamped_evaluation_dir(root: Path, prefix: str = "rate_vid") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    base = f"{prefix}_{time.strftime('%Y%m%d-%H%M%S')}"
    suffix = 0
    while True:
        candidate = root / (base if suffix == 0 else f"{base}-{suffix}")
        try:
            candidate.mkdir()
            return candidate.resolve()
        except FileExistsError:
            suffix += 1


_RESERVED_CONTEXT_FILENAMES = {
    "automated_visual_metrics.json",
    "codex_report_log.jsonl",
    "ground_truth_trajectory.jsonl",
    "input.jsonl",
    "input_clipped.jsonl",
    "meta.json",
    "output.json",
    "result.json",
    "trajectory.jsonl",
}


def _resolve_context_files(paths: Sequence[str | Path]) -> list[Path]:
    resolved: list[Path] = []
    by_name: dict[str, Path] = {}
    for value in paths:
        source = Path(value).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"Rate-video context file does not exist: {source}")
        if source.name.lower() in _RESERVED_CONTEXT_FILENAMES:
            raise ValueError(f"Reserved evaluation context filename: {source.name}")
        previous = by_name.get(source.name)
        if previous is not None and previous != source:
            raise ValueError(
                f"Rate-video context files must have unique basenames: {previous} and {source}"
            )
        if previous is None:
            by_name[source.name] = source
            resolved.append(source)
    return resolved


def _run_video_comparison_rating(
    *,
    video_path: Path,
    trajectory_path: Path,
    gt_video_path: Path,
    gt_trajectory_path: Path,
    eval_dir: Path,
    model: str | None,
    thinking_depth: str | None,
    clean: bool,
    context_files: Sequence[Path],
    evaluation_schema: EvaluationSchema,
    config: GameGymConfig,
    agent_backend: AgentBackend,
    data_builder: EvaluationDataBuilder,
) -> Path:
    buckets_dir = eval_dir / "playtest_footage"
    gt_buckets_dir = eval_dir / "ground_truth_footage"
    for video, trace, target in (
        (video_path, trajectory_path, buckets_dir),
        (gt_video_path, gt_trajectory_path, gt_buckets_dir),
    ):
        data_builder.build(
            "sessionless",
            video,
            eval_dir,
            target,
            eval_dir,
            eval_dir,
            trace,
            video_only=True,
            prompt_on_existing=False,
            expose_input_trace=False,
        )
    for source in context_files:
        shutil.copy2(source, eval_dir / source.name)
    evaluation_schema.copy_to(eval_dir / "evaluation_schema")

    from evaluation import evaluate_visual_sequences

    visual_payload = evaluate_visual_sequences(buckets_dir, gt_buckets_dir).to_dict()
    visual_path = eval_dir / "automated_visual_metrics.json"
    visual_path.unlink(missing_ok=True)

    prompt = evaluation_schema.render_prompt(
        [source.name for source in context_files]
    )
    output_path = eval_dir / "output.json"
    result_path = eval_dir / "result.json"
    output_path.unlink(missing_ok=True)
    result_path.unlink(missing_ok=True)
    command = _codex_report_command(
        config,
        eval_dir,
        prompt,
        model=model,
        thinking_depth=thinking_depth,
    )
    logs, returncode = agent_backend.run_command(command)
    (eval_dir / "codex_report_log.jsonl").write_text("".join(logs), encoding="utf-8")
    judge_result = validate_judge_output(output_path, evaluation_schema)
    result = {
        "success": judge_result["success"],
        "result": judge_result["result"],
        "auto_visual_metrics": visual_payload,
        "errors": judge_result["errors"],
    }
    result_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # Deterministic metrics are retained for callers but withheld from the judge.
    visual_path.write_text(
        json.dumps(visual_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if clean:
        shutil.rmtree(buckets_dir, ignore_errors=True)
        shutil.rmtree(gt_buckets_dir, ignore_errors=True)
    (eval_dir / "meta.json").write_text(
        json.dumps(
            {
                "sessionless": True,
                "prompt": "rate-vid-threshold",
                "threshold": True,
                "evaluation_schema": {
                    "name": evaluation_schema.name,
                    "version": evaluation_schema.version,
                    "source": str(evaluation_schema.root),
                },
                "judge": {
                    "model": model or config.model_name,
                    "thinking_depth": thinking_depth,
                },
                "clean": clean,
                "path": str(video_path),
                "gt_path": str(gt_video_path),
                "context": [
                    {"filename": source.name, "source": str(source)}
                    for source in context_files
                ],
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if returncode != 0:
        raise subprocess.CalledProcessError(returncode, command)
    return eval_dir


def judge_video(
    path: str,
    gt_path: str,
    clean: bool = False,
    context_paths: Sequence[str | Path] = (),
    threshold: bool = True,
    model: str | None = None,
    thinking_depth: str | None = None,
    output_dir: str | Path | None = None,
    schema: str | Path | None = None,
    *,
    config: GameGymConfig,
    agent_backend: AgentBackend | None = None,
    data_builder: EvaluationDataBuilder | None = None,
    recording_resolver: RecordingResolver | None = None,
) -> Path:
    """Judge two browser sessions and return the generated evaluation directory."""
    if not threshold:
        raise ValueError("Only threshold video evaluation is supported")
    agent_backend = agent_backend or CodexAgentBackend(config)
    data_builder = data_builder or EvaluationDataBuilder(config)
    recording_resolver = recording_resolver or RecordingResolver(config)
    context_files = _resolve_context_files(context_paths)
    evaluation_schema = load_evaluation_schema(schema)
    video_path, trajectory_path = recording_resolver.resolve(path)
    gt_video_path, gt_trajectory_path = recording_resolver.resolve(gt_path)
    if output_dir is None:
        evaluation_root = config.root / "recordings" / "evaluations"
    else:
        evaluation_root = Path(output_dir).expanduser()
        if not evaluation_root.is_absolute():
            evaluation_root = config.root / evaluation_root
    eval_dir = _create_timestamped_evaluation_dir(evaluation_root)
    return _run_video_comparison_rating(
        video_path=video_path,
        trajectory_path=trajectory_path,
        gt_video_path=gt_video_path,
        gt_trajectory_path=gt_trajectory_path,
        eval_dir=eval_dir,
        model=model,
        thinking_depth=thinking_depth,
        clean=clean,
        context_files=context_files,
        evaluation_schema=evaluation_schema,
        config=config,
        agent_backend=agent_backend,
        data_builder=data_builder,
    )
