"""MCP tool annotations for the pipeline's own tools.

Providers decide from these hints whether a tool call needs approval. Unannotated, every call to
``replay_result`` or ``get_progress`` went through Codex's approval reviewer (~560 reviews in two
days of builds), each re-sending a slice of the transcript. Tools that spend money (Tripo) or reach
the network (wiki research) stay unannotated on purpose.
"""

from __future__ import annotations

from mcp.types import ToolAnnotations

# Reads run-local state only.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
# Writes run-local evidence or progress (never deletes or overwrites the game) and stays offline.
LOCAL_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
