"""Frost model: leaf temperature = forecast - tonight's correction - field offset."""

from . import config

STEP_MIN = 5


def temp_at(forecast, minute):
    """Linear interpolation over [(minute, temp_c), ...], sorted by minute."""
    if minute <= forecast[0][0]:
        return forecast[0][1]
    for (m0, t0), (m1, t1) in zip(forecast, forecast[1:]):
        if m0 <= minute <= m1:
            return t0 + (t1 - t0) * (minute - m0) / (m1 - m0)
    return forecast[-1][1]


def night_correction(forecast, readings, offset_means):
    """How much colder tonight is running than forecast, from thermometer readings.

    readings: [{"fieldId", "minute", "tempC"}]. [assumption] the gap seen when
    the reading is taken holds through the night.
    """
    gaps = [temp_at(forecast, r["minute"]) - r["tempC"] - offset_means[r["fieldId"]] for r in readings]
    if not gaps:
        return 0.0
    value = sum(gaps) / (len(gaps) + config.CORRECTION_SHRINK)
    return max(config.CORRECTION_MIN_C, min(config.CORRECTION_MAX_C, value))


def assess(forecast, crop, offset_c, correction_c, now):
    """Sort one field into SAFE, SAVABLE or BEYOND from `now` to sunrise."""
    threshold = config.DAMAGE_C[crop]
    end = forecast[-1][0]
    minutes = list(range(now, end + 1, STEP_MIN)) or [end]
    leaf = [(m, temp_at(forecast, m) - correction_c - offset_c) for m in minutes]
    coldest_at, coldest = min(leaf, key=lambda pair: (pair[1], pair[0]))
    freeze_at = next((m for m, t in leaf if t <= threshold), None)

    if coldest > threshold + config.SAFE_MARGIN_C:
        status = "SAFE"
    elif coldest + config.WATER_LIFT_C < threshold:
        status = "BEYOND"
    else:
        status = "SAVABLE"

    return {
        "status": status,
        "minLeafC": round(coldest, 1),
        "thresholdC": threshold,
        "freezeAt": freeze_at,
        "deadline": freeze_at if freeze_at is not None else coldest_at,
    }
