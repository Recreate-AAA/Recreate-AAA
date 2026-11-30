"""Tasks authored from external GameGym recordings without an original project."""

import json
from pathlib import Path
import shutil


def create_task(root: Path, task_id: str, name: str, instruction: str):
    from bench_builder.program_bench import MANIFEST_NAME, _safe_id, default_manifest, load_task
    task_id = _safe_id(task_id, "task id")
    if not name.strip():
        raise ValueError("Task name is required")
    package = root.resolve() / task_id
    package.mkdir(parents=True, exist_ok=False)
    try:
        (package / "task").mkdir()
        (package / "task/index.html").write_text("<!doctype html><html><body></body></html>\n")
        (package / "recordings").mkdir()
        (package / "evaluator").mkdir()
        manifest = default_manifest(task_id=task_id, name=name, engine="webgame",
                                    instruction=instruction, source={"kind": "recordings"})
        manifest["ground_truth"] = {}
        manifest["evaluator"]["judge_cases"] = []
        (package / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n")
        task = load_task(package)
        from bench_builder.development_inputs import ensure_default
        ensure_default(task)
        return task
    except BaseException:
        shutil.rmtree(package)
        raise


def recording_folder(task) -> Path:
    from bench_builder.program_bench import _is_link_or_reparse
    folder = task.package_dir / "recordings"
    if _is_link_or_reparse(folder):
        raise ValueError("The recordings folder must not be a link")
    folder.mkdir(exist_ok=True)
    return folder


def imported_recordings(task):
    """Discover canonical sessions directly; no Builder descriptor is required."""
    from bench_builder.program_bench import ReferenceRecordingSession, _safe_id, _reject_links
    from bench_builder.evaluation.optional_backend import validate_browser_session
    from bench_builder.recording_media import session_video
    folder = task.package_dir / "recordings"
    sessions, warnings = [], []
    if not folder.exists():
        return sessions, warnings
    if folder.is_symlink():
        return [], ["The recordings folder must not be a symlink."]
    for path in sorted(folder.iterdir()):
        if not path.is_dir():
            continue
        try:
            identifier = "imported-" + _safe_id(path.name, "recording folder name")
            _reject_links(path, label="imported recording")
            validate_browser_session(path)
            metadata = json.loads((path / "session_metadata.json").read_text())
            if not isinstance(metadata, dict) or metadata.get("status") != "complete":
                raise ValueError("Session is not complete")
            sessions.append(ReferenceRecordingSession(
                session_id=identifier, track_id=path.name, status="complete",
                started_at=str(metadata.get("started_at") or ""), stopped_at="",
                session_dir=path, video_path=session_video(path),
                trajectory_path=path / "recording.jsonl", judge_trajectory_path=path / "input.jsonl",
                metadata_path=path / "session_metadata.json", screenshot_path=path / "recording.png",
                trace_path=path / "recording.trace.zip",
            ))
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError) as exc:
            # A malformed session (e.g. metadata that is not an object) must not hide the others.
            warnings.append(f"{path.name}: {exc}")
    return sessions, warnings
