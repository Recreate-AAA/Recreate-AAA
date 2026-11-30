"""Keep tests hermetic. RecreateAAA's own file: upstream's also patches the benchmark engine, which is not here."""

import pytest


@pytest.fixture(autouse=True)
def _no_host_tripo_credentials(monkeypatch, tmp_path_factory):
    """A developer's local Tripo key must not change prompts or tool bindings."""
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
def _no_heavy_side_checks(monkeypatch):
    """Replays in tests do not start the CV runtime's depth model, a browser for the controls test, or the motion
    and sound tracks; the tests of those call them directly."""
    monkeypatch.setenv("GBB_DEPTH_LAYOUT", "off")
    monkeypatch.setenv("GBB_CONTROLS_PROBE", "off")
    monkeypatch.setenv("GBB_CHANNEL_CHECKS", "off")
