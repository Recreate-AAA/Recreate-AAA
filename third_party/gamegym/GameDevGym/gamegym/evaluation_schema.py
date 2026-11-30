from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from jsonschema import Draft202012Validator


EVALUATION_SCHEMA_VERSION = "gamegym.evaluation_schema.v1"
DEFAULT_EVALUATION_SCHEMA = (
    Path(__file__).resolve().parent
    / "evaluation_schemas"
    / "threshold-default"
    / "schema.json"
)


@dataclass(frozen=True)
class EvaluationSchema:
    root: Path
    name: str
    version: str
    prompt_path: Path
    output_schema_path: Path
    prompt: str
    output_schema: dict[str, Any]

    def render_prompt(self, context_files: Sequence[str] = ()) -> str:
        sections = [self.prompt.rstrip()]
        if context_files:
            rendered = ", ".join(f"`{name}`" for name in context_files)
            sections.append(
                f"Additional context is available in: {rendered}.\n"
                "Read those files before judging and apply relevant details to the comparison."
            )
        sections.append(
            "Write the result as JSON to `./output.json`. It must conform to "
            "`./evaluation_schema/output.schema.json`. Create the file rather than "
            "printing the JSON in your response."
        )
        return "\n\n".join(sections)

    def copy_to(self, destination: Path) -> Path:
        destination.mkdir(parents=True, exist_ok=True)
        manifest = {
            "version": self.version,
            "name": self.name,
            "prompt": "prompt.md",
            "output_schema": "output.schema.json",
        }
        (destination / "schema.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (destination / "prompt.md").write_text(
            self.prompt.rstrip() + "\n", encoding="utf-8"
        )
        (destination / "output.schema.json").write_text(
            json.dumps(self.output_schema, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return destination


def _resolve_child(root: Path, value: object, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Evaluation schema field {field!r} must be a filename")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"Evaluation schema field {field!r} must stay within its directory")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"Evaluation schema field {field!r} escapes its directory")
    if not resolved.is_file():
        raise FileNotFoundError(f"Evaluation schema file does not exist: {resolved}")
    return resolved


def load_evaluation_schema(path: str | Path | None = None) -> EvaluationSchema:
    manifest_path = DEFAULT_EVALUATION_SCHEMA if path is None else Path(path).expanduser()
    if manifest_path.is_dir():
        manifest_path = manifest_path / "schema.json"
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Evaluation schema manifest does not exist: {manifest_path}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Evaluation schema manifest is invalid JSON: {manifest_path}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("Evaluation schema manifest must be a JSON object")
    if manifest.get("version") != EVALUATION_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported evaluation schema version {manifest.get('version')!r}; "
            f"expected {EVALUATION_SCHEMA_VERSION!r}"
        )
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Evaluation schema requires a non-empty name")

    root = manifest_path.parent.resolve()
    prompt_path = _resolve_child(root, manifest.get("prompt"), "prompt")
    output_schema_path = _resolve_child(
        root, manifest.get("output_schema"), "output_schema"
    )
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    if not prompt:
        raise ValueError("Evaluation schema prompt must not be empty")
    try:
        output_schema = json.loads(output_schema_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Evaluation output schema is invalid JSON: {output_schema_path}"
        ) from exc
    if not isinstance(output_schema, dict):
        raise ValueError("Evaluation output schema must be a JSON object")
    Draft202012Validator.check_schema(output_schema)
    return EvaluationSchema(
        root=root,
        name=name.strip(),
        version=EVALUATION_SCHEMA_VERSION,
        prompt_path=prompt_path,
        output_schema_path=output_schema_path,
        prompt=prompt,
        output_schema=output_schema,
    )


def validate_judge_output(
    output_path: Path, evaluation_schema: EvaluationSchema
) -> dict[str, Any]:
    if not output_path.is_file():
        return {
            "success": False,
            "result": None,
            "errors": [{"path": "$", "message": "output.json was not created"}],
        }
    try:
        result = json.loads(output_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {
            "success": False,
            "result": None,
            "errors": [
                {
                    "path": "$",
                    "message": f"output.json contains invalid JSON: {exc.msg}",
                }
            ],
        }

    validator = Draft202012Validator(evaluation_schema.output_schema)
    schema_errors = sorted(
        validator.iter_errors(result),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    errors = [
        {
            "path": "$"
            + "".join(
                f"[{part}]" if isinstance(part, int) else f".{part}"
                for part in error.absolute_path
            ),
            "message": error.message,
        }
        for error in schema_errors
    ]
    return {"success": not errors, "result": result, "errors": errors}
