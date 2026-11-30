"""ACP schema helpers shared by the acpx harness."""

from __future__ import annotations

from typing import Any, Mapping

from acp.schema import McpServerStdio


class AcpSessionError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def normalize_mcp_servers(
    servers: tuple[Mapping[str, Any], ...],
) -> tuple[dict[str, Any], ...]:
    """Copy and validate the runner-owned stdio bindings without logging their env."""
    try:
        normalized = tuple(
            McpServerStdio.model_validate(server).model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
            for server in servers
        )
        names = [server["name"] for server in normalized]
        if len(names) != len(set(names)):
            raise ValueError("duplicate MCP names")
        return normalized
    except (TypeError, ValueError):
        raise AcpSessionError("acp_mcp_config_invalid") from None


__all__ = [
    "AcpSessionError",
    "normalize_mcp_servers",
]
