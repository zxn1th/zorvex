from collections import deque

import pytest

from core.turn_taking import silence_budget_ms


def test_strong_sustained_level_extends_the_pause_budget():
    levels = [0.096, 0.104, 0.098, 0.102] * 3
    assert silence_budget_ms(deque([0.001] * 30 + levels), 0.006, 700) == 980


def test_gradual_taper_shortens_the_pause_budget():
    levels = [0.12, 0.118, 0.113, 0.107, 0.100, 0.093,
              0.084, 0.076, 0.061, 0.051, 0.042, 0.035]
    assert silence_budget_ms(levels, 0.006, 700) == 500


@pytest.mark.parametrize(("levels", "floor"), [
    ([0.10] * 11, 0.006),
    ([0.020] * 12, 0.002),
    ([0.10] * 12, 0.018),
    ([0.10] * 8 + [0.04] * 4, 0.006),
    ([0.10] * 11 + [float("nan")], 0.006),
])
def test_uncertain_endings_keep_the_default(levels, floor):
    assert silence_budget_ms(levels, floor, 700) == 700
