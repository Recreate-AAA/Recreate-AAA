"""Structured hidden WebGame assertions executed by the pinned evaluator image."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from bench_builder.webgame_playwright import (
    _install_context_diagnostics,
    _install_network_guard,
    _install_page_diagnostics,
    _new_isolated_context,
    _project,
    _serve,
)

CONTRACT_SCHEMA = "program-bench.webgame-contract.v2"
LEGACY_CONTRACT_SCHEMA = "program-bench.webgame-contract.v1"
MAX_ACTIONS = 64
MAX_WAIT_MILLISECONDS = 5_000
MAX_TOTAL_WAIT_MILLISECONDS = 15_000
MAX_TIMEOUT_SECONDS = 300
_MAX_ASSERTIONS = 64
_CONTRACT_FIELDS = {
    "schema",
    "title_contains",
    "actions",
    "visible_text",
    "selectors",
    "forbid_console_errors",
}
_ACTION_FIELDS = {
    "click": {"type", "selector"},
    "press": {"type", "key"},
    "key_down": {"type", "key"},
    "key_up": {"type", "key"},
    "wait": {"type", "milliseconds"},
}
_NAMED_KEYS = {
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "ArrowUp",
    "Backspace",
    "Delete",
    "End",
    "Enter",
    "Escape",
    "Home",
    "Insert",
    "PageDown",
    "PageUp",
    "Shift",
    "Space",
    "Tab",
}


def _validate_selector(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty CSS selector")
    selector = value.strip()
    if len(selector) > 300 or any(ord(character) < 32 for character in selector):
        raise ValueError(f"{field} is too long or contains control characters")
    return selector


def _validate_key(value: Any, *, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an allowed keyboard key")
    if value in _NAMED_KEYS or (len(value) == 1 and value.isascii() and value.isalnum()):
        return value
    raise ValueError(f"{field} must be an allowed keyboard key")


def _validate_actions(value: Any, *, legacy_schema: bool) -> list[dict[str, Any]]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise ValueError("actions must be an array")
    if legacy_schema and value:
        raise ValueError("v1 WebGame contracts cannot contain actions")
    if len(value) > MAX_ACTIONS:
        raise ValueError(f"actions cannot contain more than {MAX_ACTIONS} steps")

    normalized: list[dict[str, Any]] = []
    total_wait = 0
    for index, raw_action in enumerate(value):
        if not isinstance(raw_action, Mapping):
            raise ValueError(f"actions[{index}] must be an object")
        action_type = raw_action.get("type")
        if not isinstance(action_type, str) or action_type not in _ACTION_FIELDS:
            raise ValueError(f"actions[{index}].type is not supported")
        expected_fields = _ACTION_FIELDS[action_type]
        if set(raw_action) != expected_fields:
            raise ValueError(
                f"actions[{index}] must contain exactly {', '.join(sorted(expected_fields))}"
            )
        if action_type == "click":
            normalized.append(
                {
                    "type": action_type,
                    "selector": _validate_selector(
                        raw_action["selector"], field=f"actions[{index}].selector"
                    ),
                }
            )
        elif action_type in {"press", "key_down", "key_up"}:
            normalized.append(
                {
                    "type": action_type,
                    "key": _validate_key(raw_action["key"], field=f"actions[{index}].key"),
                }
            )
        else:
            milliseconds = raw_action["milliseconds"]
            if (
                isinstance(milliseconds, bool)
                or not isinstance(milliseconds, int)
                or not 0 <= milliseconds <= MAX_WAIT_MILLISECONDS
            ):
                raise ValueError(
                    f"actions[{index}].milliseconds must be an integer from 0 to "
                    f"{MAX_WAIT_MILLISECONDS}"
                )
            total_wait += milliseconds
            if total_wait > MAX_TOTAL_WAIT_MILLISECONDS:
                raise ValueError(
                    f"actions cannot wait more than {MAX_TOTAL_WAIT_MILLISECONDS} milliseconds"
                )
            normalized.append({"type": action_type, "milliseconds": milliseconds})
    return normalized


def validate_contract(value: Mapping[str, Any]) -> dict[str, Any]:
    unknown_fields = set(value).difference(_CONTRACT_FIELDS)
    if unknown_fields:
        raise ValueError("WebGame contract contains unknown fields: " + ", ".join(sorted(unknown_fields)))
    schema = value.get("schema")
    if schema not in {None, LEGACY_CONTRACT_SCHEMA, CONTRACT_SCHEMA}:
        raise ValueError("WebGame contract schema is not supported")
    raw_title = value.get("title_contains", "")
    if not isinstance(raw_title, str):
        raise ValueError("title_contains must be a string")
    title = raw_title.strip()
    visible_text = value.get("visible_text", [])
    selectors = value.get("selectors", [])
    if not isinstance(visible_text, list) or not all(
        isinstance(item, str) and item.strip() for item in visible_text
    ):
        raise ValueError("visible_text must be an array of non-empty strings")
    if not isinstance(selectors, list) or not all(
        isinstance(item, str) and item.strip() for item in selectors
    ):
        raise ValueError("selectors must be an array of non-empty CSS selectors")
    if len(visible_text) > _MAX_ASSERTIONS or len(selectors) > _MAX_ASSERTIONS:
        raise ValueError(f"assertion arrays cannot contain more than {_MAX_ASSERTIONS} items")
    if len(title) > 200 or any(len(item) > 500 for item in visible_text):
        raise ValueError("WebGame assertion text is too long")
    normalized_selectors = [
        _validate_selector(item, field=f"selectors[{index}]")
        for index, item in enumerate(selectors)
    ]
    forbid_console_errors = value.get("forbid_console_errors", True)
    if not isinstance(forbid_console_errors, bool):
        raise ValueError("forbid_console_errors must be a boolean")
    return {
        "schema": CONTRACT_SCHEMA,
        "title_contains": title,
        "actions": _validate_actions(
            value.get("actions", []), legacy_schema=schema == LEGACY_CONTRACT_SCHEMA
        ),
        "visible_text": [item.strip() for item in visible_text],
        "selectors": normalized_selectors,
        "forbid_console_errors": forbid_console_errors,
    }


def _remaining_timeout_ms(deadline: float) -> int:
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise TimeoutError("WebGame contract exceeded its global timeout")
    return remaining


def _execute_action(page: Any, action: Mapping[str, Any], *, deadline: float) -> None:
    action_type = action["type"]
    remaining = _remaining_timeout_ms(deadline)
    if action_type == "click":
        page.locator(action["selector"]).first.click(timeout=remaining)
    elif action_type == "press":
        page.keyboard.press(action["key"])
    elif action_type == "key_down":
        page.keyboard.down(action["key"])
    elif action_type == "key_up":
        page.keyboard.up(action["key"])
    else:
        milliseconds = int(action["milliseconds"])
        if milliseconds >= remaining:
            raise TimeoutError("WebGame contract wait exceeds its global timeout")
        page.wait_for_timeout(milliseconds)


def evaluate_contract(
    *,
    project: Path,
    contract_path: Path,
    artifacts: Path,
    timeout_seconds: int,
) -> int:
    from playwright.sync_api import sync_playwright

    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, int)
        or not 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS
    ):
        raise ValueError(f"timeout_seconds must be an integer from 1 to {MAX_TIMEOUT_SECONDS}")
    raw = json.loads(contract_path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("WebGame contract must be a JSON object")
    contract = validate_contract(raw)
    artifacts.mkdir(parents=True, exist_ok=True)
    screenshot = artifacts / "contract.png"
    report_path = artifacts / "contract-result.json"
    diagnostics: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    error = ""
    project_root = _project(project)
    try:
        with _serve(project_root) as url, sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = _new_isolated_context(browser, viewport={"width": 1280, "height": 720})
            _install_context_diagnostics(context, diagnostics)
            _install_network_guard(context, origin=url, diagnostics=diagnostics)
            page = context.new_page()
            _install_page_diagnostics(page, diagnostics)
            try:
                deadline = time.monotonic() + timeout_seconds
                page.goto(url, wait_until="networkidle", timeout=_remaining_timeout_ms(deadline))
                checks.append({"kind": "page_load", "passed": True})
                for index, action in enumerate(contract["actions"]):
                    try:
                        _execute_action(page, action, deadline=deadline)
                    except Exception:
                        checks.append(
                            {
                                "kind": "action",
                                "index": index,
                                "action": action["type"],
                                "passed": False,
                            }
                        )
                        raise
                    checks.append(
                        {
                            "kind": "action",
                            "index": index,
                            "action": action["type"],
                            "passed": True,
                        }
                    )
                if contract["title_contains"]:
                    actual_title = page.title()
                    passed = contract["title_contains"] in actual_title
                    checks.append(
                        {
                            "kind": "title_contains",
                            "expected": contract["title_contains"],
                            "passed": passed,
                        }
                    )
                for text in contract["visible_text"]:
                    locator = page.get_by_text(text, exact=False)
                    passed = any(
                        locator.nth(index).is_visible()
                        for index in range(min(locator.count(), _MAX_ASSERTIONS))
                    )
                    checks.append({"kind": "visible_text", "expected": text, "passed": passed})
                for selector in contract["selectors"]:
                    locator = page.locator(selector).first
                    passed = locator.count() > 0 and locator.is_visible()
                    checks.append({"kind": "visible_selector", "expected": selector, "passed": passed})
                page.screenshot(
                    path=str(screenshot),
                    full_page=True,
                    timeout=_remaining_timeout_ms(deadline),
                )
            finally:
                context.close()
                browser.close()
    except Exception as exc:  # Playwright errors become deterministic failed evidence.
        error = str(exc)
        checks.append({"kind": "runtime", "passed": False})
    if contract["forbid_console_errors"]:
        runtime_observed = not any(
            check.get("kind") == "runtime" and check.get("passed") is False
            for check in checks
        )
        console_clean = runtime_observed and not any(
            item.get("kind") in {"console_error", "page_error"} for item in diagnostics
        )
        checks.append({"kind": "console_clean", "passed": console_clean})
    passed = bool(checks) and all(bool(check.get("passed")) for check in checks)
    report_path.write_text(
        json.dumps(
            {
                "schema": "program-bench.webgame-contract-result.v2",
                "contract_schema": contract["schema"],
                "passed": passed,
                "checks": checks,
                "diagnostics": diagnostics,
                "error": error or None,
                "screenshot": screenshot.name if screenshot.is_file() else None,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0 if passed else 2


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m bench_builder.webgame_contract")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    return evaluate_contract(
        project=args.project,
        contract_path=args.contract,
        artifacts=args.artifacts,
        timeout_seconds=args.timeout_seconds,
    )


if __name__ == "__main__":
    raise SystemExit(main())
