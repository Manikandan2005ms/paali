"""Learning frost pockets.

A field's cold offset is kept as probabilities over a fixed grid (49 values from
-2 C to +10 C). Morning yes/no answers and thermometer readings move weight
around the grid. No training: the same answers always give the same result.
"""

import math

from . import config

GRID = [
    config.OFFSET_MIN_C + i * config.OFFSET_STEP_C
    for i in range(int(round((config.OFFSET_MAX_C - config.OFFSET_MIN_C) / config.OFFSET_STEP_C)) + 1)
]


def _normalise(weights):
    total = sum(weights)
    if total <= 0:
        raise ValueError("evidence ruled out every offset")
    return [w / total for w in weights]


def prior(mean=config.OFFSET_PRIOR_MEAN_C, sd=config.OFFSET_PRIOR_SD_C):
    return _normalise([math.exp(-0.5 * ((g - mean) / sd) ** 2) for g in GRID])


def mean(probs):
    return sum(g * p for g, p in zip(GRID, probs))


def spread(probs):
    centre = mean(probs)
    return math.sqrt(sum(p * (g - centre) ** 2 for g, p in zip(GRID, probs)))


def quantile(probs, q):
    total = 0.0
    for g, p in zip(GRID, probs):
        total += p
        if total >= q:
            return g
    return GRID[-1]


def _phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def update_frost(probs, frost: bool, min_air_c: float):
    """Morning answer. `min_air_c` is tonight's corrected minimum before the field offset."""
    weights = []
    for g, p in zip(GRID, probs):
        leaf = min_air_c - g
        p_frost = _phi((config.FROST_FORMS_AT_C - leaf) / config.LEAF_SLACK_C)
        # A floor keeps one wrong tap from ruling anything out.
        likelihood = 0.05 + 0.9 * (p_frost if frost else 1.0 - p_frost)
        weights.append(p * likelihood)
    return _normalise(weights)


def update_reading(probs, reading_c: float, reference_c: float):
    """A measured minimum at the field. Narrow likelihood, so it counts for more."""
    observed = reference_c - reading_c
    weights = [p * (math.exp(-0.5 * ((observed - g) / config.READING_SD_C) ** 2) + 1e-6) for g, p in zip(GRID, probs)]
    return _normalise(weights)
