"""Builds tonight's plan. Pure functions: same inputs, same plan.

inputs = {
  "date": "YYYY-MM-DD",                 the evening date
  "group": {...},                       pumpFlowLps, waterDepthMm, powerWindows
  "fields": [{...}],                    areaAcres, crop, stage, offsetProbs, ...
  "farmers": {farmerId: {...}},
  "forecast": [(minute, tempC)],
  "facts": [{kind, fieldId, value, minute}],
  "turns": {fieldId: {state, wateredMinutes, startedAt}},
  "outages": [(start, end)],
  "now": minute,
}
"""

import math
from datetime import date

from . import config, frost, offsets, turns as T
from .clock import to_hhmm, to_min
from .scheduler import Job, clock_at, powered_between, powered_segments, schedule

SQM_PER_ACRE = 4047


def turn_id(group_id, night_date, field_id):
    return f"{group_id}~{night_date}~{field_id}"


def pump_minutes(area_acres, depth_mm, flow_lps):
    litres = area_acres * SQM_PER_ACRE * depth_mm
    return math.ceil(litres / flow_lps / 60)


def _fact(inputs, field_id, kind):
    """Latest value of one kind of fact for a field, or None."""
    values = [f["value"] for f in inputs["facts"] if f["fieldId"] == field_id and f["kind"] == kind]
    return values[-1] if values else None


def _offset_means(inputs):
    return {f["fieldId"]: offsets.mean(f["offsetProbs"]) for f in inputs["fields"]}


def correction_for(inputs):
    means = _offset_means(inputs)
    readings = [
        {"fieldId": f["fieldId"], "minute": f["minute"], "tempC": f["value"]}
        for f in inputs["facts"] if f["kind"] == "reading"
    ]
    return frost.night_correction(inputs["forecast"], readings, means)


def _watered_recently(inputs, field):
    days_ago = _fact(inputs, field["fieldId"], "last_watered")
    if days_ago is None and field.get("lastWateredOn"):
        days_ago = (date.fromisoformat(inputs["date"]) - date.fromisoformat(field["lastWateredOn"])).days
        if days_ago == 0:          # tonight's own watering is shown as DONE instead
            return False
    return days_ago is not None and 0 <= days_ago <= config.PROTECTED_DAYS


def assess_fields(inputs):
    """Status and numbers for every field, keyed by fieldId."""
    group = inputs["group"]
    correction = correction_for(inputs)
    result = {}
    for field in inputs["fields"]:
        fid = field["fieldId"]
        crop = _fact(inputs, fid, "crop") or field["crop"]
        stage = _fact(inputs, fid, "stage") or field["stage"]
        farmer = inputs["farmers"].get(field["farmerId"], {})
        info = frost.assess(inputs["forecast"], crop, offsets.mean(field["offsetProbs"]), correction, inputs["now"])
        turn = inputs["turns"].get(fid, {})
        if turn.get("state") == T.DONE:
            info["status"] = "DONE"
        elif info["status"] != "SAFE" and _watered_recently(inputs, field):
            info["status"] = "PROTECTED"
        fairness = 1 + config.FAIRNESS_STEP * min(farmer.get("fairness", 0), config.FAIRNESS_CAP)
        info["value"] = field["areaAcres"] * config.VALUE_PER_ACRE[crop] * config.STAGE_FACTOR[stage] * fairness
        total = pump_minutes(field["areaAcres"], group["waterDepthMm"], group["pumpFlowLps"])
        info["minutesNeeded"] = max(0, total - turn.get("wateredMinutes", 0))
        info["crop"], info["stage"] = crop, stage
        result[fid] = info
    return result, correction


def _reason(info, scheduled, turn_state):
    low, limit = info["minLeafC"], info["thresholdC"]
    if info["status"] == "DONE":
        return "Watered tonight"
    if scheduled:
        return f"On shift: leaf about {low} C, water must finish before the frost"
    if info["status"] == "PROTECTED":
        return "Skipped: watered in the last few days"
    if info["status"] == "SAFE":
        return f"Skipped: safe tonight (leaf about {low} C, damage at {limit} C)"
    if info["status"] == "BEYOND":
        return f"Beyond saving: leaf about {low} C, water cannot make up the gap"
    if turn_state == T.DECLINED:
        return "Farmer declined the turn"
    if turn_state == T.NO_REPLY:
        return "No reply, turn passed on"
    return f"Not enough powered pump time before it freezes (needs {info['minutesNeeded']} min)"


def build_plan(inputs):
    fields, correction = assess_fields(inputs)
    by_id = {f["fieldId"]: f for f in inputs["fields"]}
    windows = [(to_min(a), to_min(b)) for a, b in inputs["group"]["powerWindows"]]
    now = inputs["now"]
    segments = powered_segments(windows, inputs["outages"], now)

    def deadline_of(fid):
        return powered_between(segments, fields[fid]["deadline"])

    order, used = [], 0
    pinned = set()
    # A field being watered stays first; an accepted turn keeps its place if it still fits.
    for state in (T.WATERING, T.ACCEPTED):
        for fid in sorted(inputs["turns"]):
            turn = inputs["turns"][fid]
            if turn.get("state") != state or fid not in fields:
                continue
            minutes = fields[fid]["minutesNeeded"]
            if state == T.WATERING:
                minutes = max(0, minutes - powered_between(
                    powered_segments(windows, inputs["outages"], turn["startedAt"]), now))
            elif used + minutes > deadline_of(fid):
                continue
            order.append((fid, used, used + minutes))
            used += minutes
            pinned.add(fid)

    jobs = []
    for fid, info in fields.items():
        state = inputs["turns"].get(fid, {}).get("state")
        if fid in pinned or info["status"] != "SAVABLE" or state in (T.DECLINED, T.NO_REPLY):
            continue
        jobs.append(Job(fid, info["minutesNeeded"], deadline_of(fid), info["value"]))
    chosen, _ = schedule(jobs, start=used)
    for fid in chosen:
        minutes = fields[fid]["minutesNeeded"]
        order.append((fid, used, used + minutes))
        used += minutes

    planned = []
    for fid, start_offset, end_offset in order:
        turn = inputs["turns"].get(fid, {})
        start = turn.get("startedAt") if turn.get("state") == T.WATERING else clock_at(segments, start_offset, True)
        planned.append({
            "turnId": turn_id(inputs["group"]["groupId"], inputs["date"], fid),
            "fieldId": fid,
            "farmerId": by_id[fid]["farmerId"],
            "start": to_hhmm(start),
            "end": to_hhmm(clock_at(segments, end_offset, False)),
            "minutes": end_offset - start_offset,
        })

    scheduled = {t["fieldId"] for t in planned}
    dropped = sorted(
        fid for fid, info in fields.items()
        if info["status"] == "SAVABLE" and fid not in scheduled
        and inputs["turns"].get(fid, {}).get("state") not in (T.DECLINED, T.NO_REPLY)
    )
    field_rows = []
    for fid in sorted(fields):
        info = fields[fid]
        state = inputs["turns"].get(fid, {}).get("state")
        field_rows.append({
            "fieldId": fid,
            "status": info["status"],
            "minLeafC": info["minLeafC"],
            "freezeAt": to_hhmm(info["freezeAt"]) if info["freezeAt"] is not None else None,
            "minutesNeeded": info["minutesNeeded"],
            "valueRupees": round(info["value"]),
            "reason": _reason(info, fid in scheduled, state),
        })

    on_shift = {t["farmerId"] for t in planned}
    on_shift |= {by_id[fid]["farmerId"] for fid, t in inputs["turns"].items()
                 if fid in by_id and t.get("state") == T.DONE}
    return {
        "groupId": inputs["group"]["groupId"],
        "date": inputs["date"],
        "asOf": to_hhmm(now),
        "correctionC": round(correction, 1),
        "headline": {
            "onShift": len(on_shift),
            "canSleep": len(inputs["farmers"]) - len(on_shift),
            "atRisk": sum(1 for r in field_rows if r["status"] in ("SAVABLE", "BEYOND")),
            "beyondSaving": sum(1 for r in field_rows if r["status"] == "BEYOND"),
            "noTime": len(dropped),
        },
        "fields": field_rows,
        "turns": planned,
        "dropped": dropped,
    }


def fingerprint(plan):
    """What makes two plans the same plan."""
    return (
        tuple((t["fieldId"], t["start"], t["end"]) for t in plan["turns"]),
        tuple((f["fieldId"], f["status"]) for f in plan["fields"]),
        tuple(plan["dropped"]),
    )


def needs_captain(approved, plan, turn_states):
    """The first plan of the night, and dropping a savable or accepted turn, need a yes."""
    if approved is None:
        return bool(plan["turns"])
    now_in = {t["fieldId"] for t in plan["turns"]}
    status = {f["fieldId"]: f["status"] for f in plan["fields"]}
    for turn in approved["turns"]:
        fid = turn["fieldId"]
        state = turn_states.get(fid)
        if fid in now_in or state in T.FINISHED:
            continue
        if state == T.ACCEPTED or status.get(fid) == "SAVABLE":
            return True
    return False


# ---------------------------------------------------------------- value of asking

# Possible answers to each kind of question: (probability, answer). [assumption]
ANSWERS = {
    "reading": [(0.3, 1.5), (0.4, 4.0), (0.3, 6.5)],          # forecast minus thermometer
    "last_watered": [(0.25, 1), (0.75, 10)],                   # days ago
    "stage": [(0.5, "flowering"), (0.5, "vegetative")],
}


def _value_of_order(inputs, order):
    """What a fixed watering order would actually save if `inputs` is the truth."""
    fields, _ = assess_fields(inputs)
    windows = [(to_min(a), to_min(b)) for a, b in inputs["group"]["powerWindows"]]
    segments = powered_segments(windows, inputs["outages"], inputs["now"])
    used, saved = 0, 0.0
    for fid in order:
        info = fields[fid]
        if info["status"] != "SAVABLE":
            continue
        used += info["minutesNeeded"]
        if used <= powered_between(segments, info["deadline"]):
            saved += info["value"]
    return saved


def value_of_asking(inputs, unknown):
    """unknown = {"fieldId", "kind"}. Would any answer change tonight's plan, and by how much?"""
    kind, fid = unknown["kind"], unknown["fieldId"]
    baseline = [t["fieldId"] for t in build_plan(inputs)["turns"]]
    gain, changes = 0.0, False
    for probability, answer in ANSWERS[kind]:
        value = answer
        if kind == "reading":
            value = frost.temp_at(inputs["forecast"], inputs["now"]) - answer
        fact = {"kind": kind, "fieldId": fid, "value": value, "minute": inputs["now"]}
        world = {**inputs, "facts": inputs["facts"] + [fact]}
        best = [t["fieldId"] for t in build_plan(world)["turns"]]
        changes = changes or best != baseline
        gain += probability * max(0.0, _value_of_order(world, best) - _value_of_order(world, baseline))
    # A field whose offset is uncertain gives a less useful reading.
    if kind == "reading":
        field = next(f for f in inputs["fields"] if f["fieldId"] == fid)
        gain /= 1 + offsets.spread(field["offsetProbs"]) / 10
    return {
        "fieldId": fid,
        "kind": kind,
        "changesPlan": changes,
        "gainRupees": round(gain),
        "worthAsking": changes and gain >= config.MIN_GAIN_RUPEES,
    }
