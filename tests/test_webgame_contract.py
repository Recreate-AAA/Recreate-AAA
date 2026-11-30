import json

import pytest

from bench_builder.webgame_contract import evaluate_contract, parse_args, validate_contract


def test_contract_validation_normalizes_frontend_assertions():
    contract = validate_contract(
        {
            "title_contains": "Obstacle course",
            "actions": [
                {"type": "click", "selector": "#start"},
                {"type": "key_down", "key": "ArrowRight"},
                {"type": "wait", "milliseconds": 25},
                {"type": "key_up", "key": "ArrowRight"},
                {"type": "press", "key": "x"},
            ],
            "visible_text": ["Score", "Finish"],
            "selectors": ["canvas", "#hud"],
            "forbid_console_errors": True,
        }
    )

    assert contract == {
        "schema": "program-bench.webgame-contract.v2",
        "title_contains": "Obstacle course",
        "actions": [
            {"type": "click", "selector": "#start"},
            {"type": "key_down", "key": "ArrowRight"},
            {"type": "wait", "milliseconds": 25},
            {"type": "key_up", "key": "ArrowRight"},
            {"type": "press", "key": "x"},
        ],
        "visible_text": ["Score", "Finish"],
        "selectors": ["canvas", "#hud"],
        "forbid_console_errors": True,
    }


def test_v1_contract_remains_compatible_as_an_empty_action_sequence():
    contract = validate_contract(
        {
            "schema": "program-bench.webgame-contract.v1",
            "title_contains": "Legacy game",
            "visible_text": ["Ready"],
            "selectors": ["canvas"],
            "forbid_console_errors": True,
        }
    )

    assert contract["schema"] == "program-bench.webgame-contract.v2"
    assert contract["actions"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"visible_text": "Score"},
        {"selectors": [""]},
        {"selectors": ["x" * 301]},
        {"unknown": "field"},
        {"actions": [{"type": "navigate", "url": "https://example.com"}]},
        {"actions": [{"type": "click", "selector": "#start", "url": "/secret"}]},
        {"actions": [{"type": "click", "selector": "#start", "path": "C:/secret"}]},
        {"actions": [{"type": ["click"], "selector": "#start"}]},
        {"actions": [{"type": "press", "key": "Control+L"}]},
        {"actions": [{"type": "wait", "milliseconds": 5_001}]},
        {"actions": [{"type": "wait", "milliseconds": 4_000}] * 4},
        {"actions": [{"type": "press", "key": "Enter"}] * 65},
    ],
)
def test_contract_validation_rejects_ambiguous_or_oversized_fields(payload):
    with pytest.raises(ValueError):
        validate_contract(payload)


def test_contract_serialization_is_stable():
    first = validate_contract(
        {
            "actions": [
                {"selector": "#start", "type": "click"},
                {"milliseconds": 10, "type": "wait"},
            ],
            "visible_text": ["Started"],
        }
    )
    second = validate_contract(
        {
            "visible_text": ["Started"],
            "actions": [
                {"type": "click", "selector": "#start"},
                {"type": "wait", "milliseconds": 10},
            ],
        }
    )

    assert json.dumps(first, sort_keys=True, separators=(",", ":")) == json.dumps(
        second, sort_keys=True, separators=(",", ":")
    )


def _interactive_project(tmp_path, *, console_error: bool = False):
    project = tmp_path / "project"
    project.mkdir()
    error_line = "console.error('fixture failure');" if console_error else ""
    (project / "index.html").write_text(
        f"""<!doctype html>
<html>
  <head><title>Action game</title></head>
  <body>
    <button id="start">Start</button>
    <div id="status">Idle</div>
    <script>
      {error_line}
      let started = false;
      let movingRight = false;
      const status = document.querySelector('#status');
      document.querySelector('#start').addEventListener('click', () => {{
        started = true;
        status.textContent = 'Started';
      }});
      addEventListener('keydown', event => {{
        if (started && event.key === 'ArrowRight') movingRight = true;
        if (movingRight && event.key === 'x') {{
          status.textContent = 'Course complete';
          status.className = 'ready';
        }}
      }});
      addEventListener('keyup', event => {{
        if (event.key === 'ArrowRight' && movingRight) status.dataset.moved = 'right';
      }});
    </script>
  </body>
</html>
""",
        encoding="utf-8",
    )
    return project


def _write_contract(tmp_path, payload):
    path = tmp_path / "contract.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_contract_executes_actions_before_post_step_assertions(tmp_path):
    project = _interactive_project(tmp_path)
    artifacts = tmp_path / "artifacts"
    contract_path = _write_contract(
        tmp_path,
        {
            "actions": [
                {"type": "click", "selector": "#start"},
                {"type": "key_down", "key": "ArrowRight"},
                {"type": "wait", "milliseconds": 25},
                {"type": "key_up", "key": "ArrowRight"},
                {"type": "press", "key": "x"},
            ],
            "visible_text": ["Course complete"],
            "selectors": ["#status.ready[data-moved='right']"],
        },
    )

    assert (
        evaluate_contract(
            project=project,
            contract_path=contract_path,
            artifacts=artifacts,
            timeout_seconds=10,
        )
        == 0
    )
    report = json.loads((artifacts / "contract-result.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert [check["action"] for check in report["checks"] if check["kind"] == "action"] == [
        "click",
        "key_down",
        "wait",
        "key_up",
        "press",
    ]
    assert report["error"] is None


def test_contract_fails_closed_on_console_error(tmp_path):
    project = _interactive_project(tmp_path, console_error=True)
    artifacts = tmp_path / "artifacts"
    contract_path = _write_contract(tmp_path, {"visible_text": ["Idle"]})

    assert (
        evaluate_contract(
            project=project,
            contract_path=contract_path,
            artifacts=artifacts,
            timeout_seconds=10,
        )
        == 2
    )
    report = json.loads((artifacts / "contract-result.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert any(check == {"kind": "console_clean", "passed": False} for check in report["checks"])


def test_contract_keeps_guard_blocked_third_party_resource_noise_auditable(tmp_path):
    project = _interactive_project(tmp_path)
    index = project / "index.html"
    index.write_text(
        index.read_text(encoding="utf-8").replace(
            "</head>",
            '<script src="https://www.google-analytics.com/analytics.js"></script></head>',
        ),
        encoding="utf-8",
    )
    artifacts = tmp_path / "artifacts"
    contract_path = _write_contract(tmp_path, {"visible_text": ["Idle"]})

    assert (
        evaluate_contract(
            project=project,
            contract_path=contract_path,
            artifacts=artifacts,
            timeout_seconds=10,
        )
        == 0
    )
    report = json.loads((artifacts / "contract-result.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert any(
        item["kind"] == "network_guard_console"
        for item in report["diagnostics"]
    )
    assert any(
        item["kind"] == "request_blocked" for item in report["diagnostics"]
    )


def test_contract_fails_closed_when_action_exceeds_global_timeout(tmp_path):
    project = _interactive_project(tmp_path)
    artifacts = tmp_path / "artifacts"
    contract_path = _write_contract(
        tmp_path,
        {"actions": [{"type": "click", "selector": "#never-exists"}]},
    )

    assert (
        evaluate_contract(
            project=project,
            contract_path=contract_path,
            artifacts=artifacts,
            timeout_seconds=1,
        )
        == 2
    )
    report = json.loads((artifacts / "contract-result.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert any(check["kind"] == "action" and check["passed"] is False for check in report["checks"])
    assert any(check == {"kind": "runtime", "passed": False} for check in report["checks"])


def test_contract_cli_uses_only_typed_paths(tmp_path):
    parsed = parse_args(
        [
            "--project",
            str(tmp_path / "project"),
            "--contract",
            str(tmp_path / "contract.json"),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--timeout-seconds",
            "30",
        ]
    )

    assert parsed.project == tmp_path / "project"
    assert parsed.contract == tmp_path / "contract.json"
    assert parsed.artifacts == tmp_path / "artifacts"
    assert parsed.timeout_seconds == 30
