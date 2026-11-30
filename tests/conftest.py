import pytest


@pytest.fixture(autouse=True)
def _no_host_tripo_credentials(monkeypatch, tmp_path_factory):
    """Keep builds hermetic: a developer's local Tripo key must not change prompts or MCP bindings."""
    from bench_builder import tripo_tools

    monkeypatch.delenv("TRIPO_API_KEY", raising=False)
    monkeypatch.setattr(tripo_tools, "KEY_FILE", tmp_path_factory.getbasetemp() / "no-tripo.env")


@pytest.fixture(autouse=True)
def _private_heavy_job_slots(monkeypatch, tmp_path_factory):
    """Tests must not queue behind (or block) replays of a build running from this checkout."""
    from bench_builder import heavy_jobs

    monkeypatch.setenv(heavy_jobs.LOCK_DIR_ENV, str(tmp_path_factory.mktemp("heavy-job-locks")))
    monkeypatch.delenv(heavy_jobs.LIMIT_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_contract_audit_reviewers(monkeypatch):
    """A finished Video Agent job must not start real Claude reviewers; audit tests opt back in."""
    from bench_builder import contract_audit

    monkeypatch.setenv(contract_audit.ENABLE_ENV, "off")


@pytest.fixture(autouse=True)
def _claude_login_is_not_probed(monkeypatch):
    """Probes must not depend on whether this machine's Claude Code happens to be signed in."""
    from bench_builder.harness_plugins import acpx

    monkeypatch.setattr(acpx, "_claude_signed_out", lambda _cwd: "")


@pytest.fixture(autouse=True)
def _no_depth_model_in_review_packets(monkeypatch):
    """Review packets must not start the CV environment's depth model; layout_metric tests call it directly."""
    from bench_builder import independent_review

    monkeypatch.setenv(independent_review.DEPTH_LAYOUT_ENV, "off")
    monkeypatch.setenv(independent_review.CONTROLS_PROBE_ENV, "off")   # the hands-on controls test starts a browser
    monkeypatch.setenv("GBB_CHANNEL_CHECKS", "off")   # motion and sound tracks of replays: tested on their own
