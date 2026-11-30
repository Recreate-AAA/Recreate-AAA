"""The controller fit's arithmetic on synthetic tracks (the worker itself runs in the CV runtime)."""
import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

WORKER = Path(__file__).resolve().parents[1] / "bench_builder" / "controller_fit_worker.py"


@pytest.fixture(scope="module")
def fit():
    spec = importlib.util.spec_from_file_location("controller_fit_worker", WORKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _turn_tracks(hfov, degrees_per_frame, frames=40, size=(360, 640), seed=0):
    """Far points seen by a camera that only turns: each ray's bearing shifts by the same angle."""
    rng = np.random.default_rng(seed)
    f = size[1] / 2 / math.tan(math.radians(hfov) / 2)
    out = []
    for _ in range(frames):
        x = rng.uniform(-size[1] / 2 + 20, size[1] / 2 - 20, 120)
        y = rng.uniform(-0.1 * size[0], 0.1 * size[0], 120)
        moved = f * np.tan(np.arctan2(x, f) - math.radians(degrees_per_frame))
        out.append(np.column_stack([x, y, moved - x + rng.normal(0, 0.05, 120), rng.normal(0, 0.05, 120)]).astype(np.float32))
    return out, size


@pytest.mark.parametrize("hfov", [60.0, 89.0, 102.0])
def test_the_field_of_view_comes_from_how_a_turn_bends_across_the_picture(fit, hfov):
    tracks, size = _turn_tracks(hfov, 3.0)
    solved, used = fit.focal_from_turning(tracks, np.ones(len(tracks), bool), size)
    assert abs(solved - hfov) <= 1.0 and used == len(tracks)


def test_too_little_turning_gives_no_field_of_view(fit):
    tracks, size = _turn_tracks(80.0, 3.0, frames=8)
    assert fit.focal_from_turning(tracks, np.ones(len(tracks), bool), size)[0] is None


def test_a_rate_is_split_between_the_inputs_that_cause_it(fit):
    fps, n = 30.0, 600
    walk, sprint = np.zeros(n), np.zeros(n)
    walk[60:360], sprint[200:300] = 1, 1
    pairs = fit.with_pairs({"KeyW": walk, "ShiftLeft": sprint}, fps)
    assert set(pairs) == {"KeyW", "KeyW+ShiftLeft"}          # the sprint key is never held alone
    dt = np.full(n, 1 / fps)
    measured = (2.0 * walk + 1.5 * walk * sprint) * dt + np.random.default_rng(1).normal(0, 0.002, n)
    measured[100:110] = np.nan                               # frames the picture could not be measured in
    gains, rate, _ = fit.regress(measured, pairs, fps, dt)
    assert gains["KeyW"] == pytest.approx(2.0, abs=0.1) and gains["KeyW+ShiftLeft"] == pytest.approx(1.5, abs=0.15)


def test_an_input_is_not_fitted_where_the_rate_was_rarely_measured(fit):
    fps, n = 30.0, 300
    walk, jump = np.zeros(n), np.zeros(n)
    walk[30:200], jump[220:260] = 1, 1
    measured = 2.0 * walk / fps
    measured[220:260] = np.nan
    gains, _rate, _ = fit.regress(measured, {"KeyW": walk, "Space": jump}, fps, np.full(n, 1 / fps))
    assert "Space" not in gains and gains["KeyW"] == pytest.approx(2.0, abs=0.05)


def test_inputs_always_held_together_stay_one_input(fit):
    a = np.zeros(200)
    a[50:150] = 1
    assert set(fit.with_pairs({"KeyW": a, "KeyL": a.copy()}, 30.0)) == {"KeyW", "KeyL"}
