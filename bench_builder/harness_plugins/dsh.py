"""DeepSeek Harness plugin using its native persistent web session."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Mapping

from bench_builder.harness_plugins.base import (
    HarnessCapability,
    HarnessMetricsUpdate,
    HarnessModelChoice,
    HarnessPluginDescriptor,
    HarnessPluginError,
    HarnessProfile,
    HarnessRunRequest,
    HarnessRunResult,
)
from gamedev_bench_harness import resolve_harness_command, session_name
from gamedev_bench_harness.dsh_web import (
    DshWebError,
    DshWebServiceManager,
    lane_session_id,
)


_GOAL_ACTION = re.compile(
    r"[\"'](?:action|status|phase)[\"']\s*:\s*[\"'](complete|blocked)[\"']",
    re.IGNORECASE,
)


def _goal_status(trace: list[dict[str, Any]]) -> str | None:
    """Read DSH's durable goal transition or terminal update_goal call."""

    for entry in reversed(trace):
        if entry.get("event") == "goal_change":
            goal = entry.get("goal")
            if isinstance(goal, Mapping):
                status = str(goal.get("phase") or goal.get("status") or "").casefold()
                if status in {"complete", "blocked"}:
                    return status
        if entry.get("event") == "tool_call" and entry.get("name") == "update_goal":
            arguments = entry.get("arguments")
            if isinstance(arguments, Mapping):
                status = str(
                    arguments.get("action")
                    or arguments.get("status")
                    or arguments.get("phase")
                    or ""
                ).casefold()
                if status in {"complete", "blocked"}:
                    return status
            match = _GOAL_ACTION.search(str(arguments or ""))
            if match:
                return match.group(1).casefold()
    return None


class DshHarnessPlugin:
    descriptor = HarnessPluginDescriptor(
        plugin_id="dsh",
        display_name="DeepSeek Harness",
        description="Native DSH web sessions with durable history and tool traces.",
        agents=("dsh",),
        default_agent="dsh",
        supports_streaming=True,
        supports_sessions=True,
        supports_cancel=True,
        supports_goal_mode=True,
        default_model=None,
        assurance="diagnostic_dsh_session_v1",
        formal=False,
        events_name="dsh-events.jsonl",
    )

    def validate_options(self, options: Mapping[str, Any] | None) -> dict[str, str]:
        raw = dict(options or {})
        unexpected = sorted(set(raw) - {"binary", "preset", "provider", "base_port"})
        if unexpected:
            raise HarnessPluginError(
                "DSH plugin options are not supported: " + ", ".join(unexpected)
            )
        port = str(raw.get("base_port") or 3082)
        if not port.isdigit() or not 1024 <= int(port) <= 65535:
            raise HarnessPluginError("DSH base_port must be between 1024 and 65535")
        return {
            "binary": str(raw.get("binary") or "dsh"),
            "preset": str(raw.get("preset") or "standard"),
            "provider": str(raw.get("provider") or ""),
            "base_port": port,
        }

    def probe(
        self, project_root: Path, options: Mapping[str, str]
    ) -> HarnessCapability:
        normalized = self.validate_options(options)
        env = dict(os.environ)
        binary, argv = resolve_harness_command(
            normalized["binary"], ("--version",), env
        )
        try:
            completed = subprocess.run(
                [binary, *argv],
                cwd=str(project_root),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return HarnessCapability(
                plugin_id=self.descriptor.plugin_id,
                ready=False,
                version=None,
                reason=f"DSH probe failed: {exc}",
            )
        lines = (completed.stdout or completed.stderr or "").strip().splitlines()
        version = lines[-1].strip() if lines else None
        ready = completed.returncode == 0 and bool(version)
        return HarnessCapability(
            plugin_id=self.descriptor.plugin_id,
            ready=ready,
            version=version,
            reason="DSH is ready." if ready else "DSH is unavailable.",
        )

    def profile(
        self, *, runtime_engine: str, model: str, options: Mapping[str, str]
    ) -> HarnessProfile:
        normalized = self.validate_options(options)
        return HarnessProfile(
            profile_id="dsh-session",
            display_name=(f"DeepSeek Harness · {model}" if model else "DeepSeek Harness"),
            image="lite://harness-plugin/dsh",
            argv=(normalized["binary"], "web"),
            runtime_engines=(runtime_engine.strip().casefold(),),
        )

    def models(
        self, project_root: Path, options: Mapping[str, str]
    ) -> tuple[HarnessModelChoice, ...]:
        normalized = self.validate_options(options)
        manager = DshWebServiceManager(
            home=project_root / "runs" / "harness-models" / "dsh",
            base_port=int(normalized["base_port"]),
            cwd=project_root,
        )

        async def discover() -> dict[str, Any]:
            try:
                client = await manager.client(binary=normalized["binary"])
                return await client.model_catalog()
            finally:
                await manager.shutdown()

        try:
            catalog = asyncio.run(discover())
        except (DshWebError, OSError, RuntimeError) as exc:
            raise HarnessPluginError(f"DSH model discovery failed: {exc}") from exc
        if not isinstance(catalog, Mapping) or not isinstance(catalog.get("groups"), list):
            raise HarnessPluginError("DSH model discovery returned an invalid catalog")
        choices: list[HarnessModelChoice] = []
        for group in catalog["groups"]:
            provider = group.get("id") if isinstance(group, Mapping) else None
            provider_name = group.get("name") if isinstance(group, Mapping) else None
            models = group.get("models") if isinstance(group, Mapping) else None
            if not isinstance(provider, str) or not provider.strip() or not isinstance(models, list):
                continue
            provider = provider.strip()
            provider_name = (
                provider_name.strip() if isinstance(provider_name, str) else ""
            ) or provider
            for item in models:
                model_id = item.get("id") if isinstance(item, Mapping) else None
                label = item.get("name") if isinstance(item, Mapping) else None
                if isinstance(model_id, str) and model_id.strip():
                    model_id = model_id.strip()
                    label = (label.strip() if isinstance(label, str) else "") or model_id
                    choices.append(
                        HarnessModelChoice(
                            model_id,
                            f"{provider_name} / {label}",
                            {**normalized, "provider": provider},
                        )
                    )
        if not choices and catalog.get("failures"):
            raise HarnessPluginError("DSH model discovery failed for all reported providers")
        return tuple(choices)

    def run(self, request: HarnessRunRequest) -> HarnessRunResult:
        options = self.validate_options(request.options)
        capability = self.probe(request.candidate, options)
        if not capability.ready:
            raise HarnessPluginError(capability.reason)
        try:
            prompt = request.prompt_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise HarnessPluginError("DSH prompt is unreadable") from exc

        request.evidence_dir.mkdir(parents=True, exist_ok=True)
        events_path = request.evidence_dir / self.descriptor.events_name
        state_path = request.evidence_dir / "dsh-session.json"
        conversation_id = request.conversation_id.strip() or str(
            request.candidate.resolve()
        )
        session_id = lane_session_id(session_name(conversation_id, "builder"))
        session_root = (
            request.candidate.parent.parent
            / ".harness-sessions"
            / "dsh"
            / session_name(conversation_id, "builder")
        )
        home = session_root / "home"
        workspace = session_root / "workspace"
        if workspace.exists():
            shutil.rmtree(workspace)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(request.candidate, workspace)
        manager = DshWebServiceManager(
            home=home,
            base_port=int(options["base_port"]),
            cwd=workspace,
        )
        trace: list[dict[str, Any]] = []
        text = ""
        error_code = ""
        cancelled = False
        attempts = 0

        async def execute() -> None:
            nonlocal trace, text, error_code, cancelled, attempts
            client = None
            since_seq = -1
            prompt_sent = False
            try:
                for reconnect in range(max(0, int(request.retry_count)) + 1):
                    attempts = reconnect + 1
                    try:
                        if client is None:
                            client = await manager.client(binary=options["binary"])
                        await client.ensure_session(
                            session_id, str(workspace.resolve()), options["preset"]
                        )
                        if request.model and options["provider"]:
                            await client.select_model(
                                session_id, options["provider"], request.model
                            )
                        baseline = await client.session_row(session_id)
                        baseline_seq = (
                            int(baseline.get("projections", {}).get("asOfSeq", -1))
                            if baseline
                            else -1
                        )
                        if not prompt_sent:
                            if reconnect and baseline_seq > since_seq:
                                prompt_sent = True
                            else:
                                since_seq = baseline_seq
                                await client.prompt(
                                    session_id,
                                    prompt,
                                    request_id=f"builder-{request.turn_index}-{attempts}",
                                )
                                prompt_sent = True
                        wait = asyncio.create_task(
                            client.wait_turn(
                                session_id,
                                inactivity_seconds=request.timeout_seconds,
                                retry_count=request.retry_count,
                            )
                        )
                        while not wait.done():
                            if (
                                request.cancel_requested is not None
                                and request.cancel_requested()
                            ):
                                cancelled = True
                                await client.cancel(session_id)
                                wait.cancel()
                                with contextlib.suppress(asyncio.CancelledError):
                                    await wait
                                return
                            await asyncio.sleep(0.1)
                        final_seq = await wait
                        turn = await client.read_turn(session_id, final_seq)
                        trace = await client.read_trace(
                            session_id, final_seq, since_seq
                        )
                        text = turn.text
                        if turn.reason != "completed":
                            error_code = "process_failed"
                        return
                    except DshWebError as exc:
                        error_code = exc.code
                        if reconnect < max(0, int(request.retry_count)) and exc.code in {
                            "service_unreachable",
                            "service_not_running",
                            "service_unauthorized",
                        }:
                            client = None
                            continue
                        return
            finally:
                await manager.shutdown()

        started_at = time.time()
        try:
            asyncio.run(execute())
        except (OSError, RuntimeError, ValueError) as exc:
            raise HarnessPluginError(f"DSH execution failed: {exc}") from exc
        finished_at = time.time()
        if workspace.is_dir():
            shutil.rmtree(request.candidate)
            shutil.copytree(workspace, request.candidate)

        events = [
            {"type": "dsh_trace", **entry} for entry in trace
        ]
        events.append(
            {
                "type": "dsh_turn",
                "session_id": session_id,
                "turn_index": request.turn_index,
                "status": "cancelled" if cancelled else error_code or "completed",
                "text": text,
            }
        )
        events_path.write_text(
            "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
            encoding="utf-8",
        )
        state_path.write_text(
            json.dumps(
                {
                    "schema": "gamedev-bench.dsh-session.v1",
                    "conversation_id": conversation_id,
                    "session_id": session_id,
                    "turn_index": request.turn_index,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        timed_out = error_code == "wall_timeout"
        goal_status = _goal_status(trace) if request.goal_mode else None
        returncode = (
            130
            if cancelled
            else 124
            if timed_out
            else 2
            if goal_status == "blocked"
            else 0
            if not error_code and (not request.goal_mode or goal_status == "complete")
            else 1
        )
        status = (
            "cancelled" if cancelled else "timed_out" if timed_out else "blocked"
            if goal_status == "blocked"
            else "complete"
            if returncode == 0 else "failed"
        )
        if request.metrics is not None:
            request.metrics.publish(
                HarnessMetricsUpdate(status=status, rounds=request.turn_index)
            )
        evidence = {
            "schema": "program-bench.harness-plugin-attestation.v1",
            "status": "diagnostic",
            "plugin_id": self.descriptor.plugin_id,
            "plugin_version": capability.version,
            "formal": False,
            "event_stream": "dsh_events",
            "conversation_id": conversation_id,
            "turn_index": request.turn_index,
            "session_id": session_id,
            "attempts": attempts,
            "goal_mode": request.goal_mode,
            "goal_satisfied": goal_status == "complete" if request.goal_mode else None,
            "goal_status": goal_status,
            "goal_strategy": "dsh_goal_driver" if request.goal_mode else "single_turn",
            "cancelled": cancelled,
            "started_at_unix": round(started_at, 6),
            "finished_at_unix": round(finished_at, 6),
        }
        return HarnessRunResult(
            command=(options["binary"], "web"),
            returncode=returncode,
            stdout=text,
            stderr=error_code,
            duration_seconds=max(0.0, finished_at - started_at),
            timed_out=timed_out,
            evidence=evidence,
            events_name=self.descriptor.events_name,
            artifacts={"harness_session": state_path.name},
            status=status,
        )


PLUGIN = DshHarnessPlugin()


__all__ = ["DshHarnessPlugin", "PLUGIN"]
