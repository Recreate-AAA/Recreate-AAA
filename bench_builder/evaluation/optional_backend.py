"""Load the evaluation backend lazily, with an actionable installation error."""

from importlib import import_module
from pathlib import Path


def require_backend(module="gamegym"):
    try:
        return import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name not in {"gamegym", "evaluation"} and not str(exc.name).startswith(("gamegym.", "evaluation.")):
            raise
        raise ValueError(
            "GameGym evaluation is unavailable. Run uv sync from the Builder repository "
            "to install the vendored recording, replay and judging backend."
        ) from exc


def backend_callable(name, module="gamegym"):
    def call(*args, **kwargs):
        return getattr(require_backend(module), name)(*args, **kwargs)
    return call


_valid_sessions: dict[str, tuple[tuple[int, int], ...]] = {}


def validate_browser_session(session: Path) -> None:
    """Raise like ``load_browser_session`` for an incomplete session.

    Recording lists are polled; a session's events are parsed again only when its files change.
    """
    signature = tuple((item.st_size, item.st_mtime_ns) for item in (
        (session / name).stat() for name in ("session_metadata.json", "input.jsonl")))
    if _valid_sessions.get(str(session)) != signature:
        require_backend().load_browser_session(session)
        _valid_sessions[str(session)] = signature
