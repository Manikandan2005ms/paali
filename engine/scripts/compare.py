"""Paali against a fixed rota and against waking everyone, on simulated nights.

    python engine/scripts/compare.py            (no AWS, no extra libraries)

READ THIS BEFORE QUOTING A NUMBER. The "truth" in this simulation is drawn from
the same frost model Paali plans with, plus noise. It shows how much deciding
and asking help *if the model is right*. It says nothing about real accuracy.
"""

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from paali import frost, offsets, planner  # noqa: E402
from paali.clock import to_min  # noqa: E402
from paali.scheduler import powered_between, powered_segments  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "data"
NIGHTS = 500
SEED = 2023


def load():
    demo = json.loads((DATA / "demo_group.json").read_text(encoding="utf-8"))
    weather = json.loads((DATA / "churu_2023-01-13.json").read_text(encoding="utf-8"))
    forecast = [(to_min(p["time"]), p["tempC"]) for p in weather["hourly"]]
    return demo, forecast


def inputs_for(demo, forecast, priors, facts):
    fields = [{**f, "offsetProbs": priors[f["fieldId"]]} for f in demo["fields"]]
    return {"date": "2023-01-13", "group": demo["group"], "fields": fields,
            "farmers": {f["farmerId"]: f for f in demo["farmers"]},
            "forecast": forecast, "facts": facts, "turns": {}, "outages": [], "now": to_min("17:00")}


def true_fields(demo, forecast, offset, correction):
    result = {}
    for f in demo["fields"]:
        fid = f["fieldId"]
        info = frost.assess(forecast, f["crop"], offset[fid], correction, to_min("17:00"))
        info["value"] = f["areaAcres"] * planner.config.VALUE_PER_ACRE[f["crop"]] * planner.config.STAGE_FACTOR[f["stage"]]
        info["minutes"] = planner.pump_minutes(f["areaAcres"], 25, 8)
        result[fid] = info
    return result


def saved_by(order, truth, segments):
    """Water fields in `order`; count the value of those truly saved. Returns (value, turns run)."""
    used, value, turns = 0, 0.0, 0
    for fid in order:
        info = truth[fid]
        if used + info["minutes"] > powered_between(segments, segments[-1][1]):
            continue
        used += info["minutes"]
        turns += 1
        if info["status"] == "SAVABLE" and used <= powered_between(segments, info["deadline"]):
            value += info["value"]
    return value, turns


def main():
    demo, forecast = load()
    rng = random.Random(SEED)
    segments = powered_segments([(to_min("23:00"), to_min("05:00"))], [], to_min("17:00"))
    ids = [f["fieldId"] for f in demo["fields"]]
    priors = {f["fieldId"]: offsets.prior(f["offsetPriorC"]) for f in demo["fields"]}
    totals = {name: [0.0, 0] for name in ("paali", "rota", "wake_everyone", "perfect_knowledge")}
    rota_wins = 0

    for night in range(NIGHTS):
        correction = rng.uniform(0.0, 5.5)       # mild nights to hard frost
        offset = {f["fieldId"]: f["offsetPriorC"] + rng.gauss(0, 0.8) for f in demo["fields"]}
        truth = true_fields(demo, forecast, offset, correction)

        reading = frost.temp_at(forecast, to_min("17:00")) - correction - offset["f01"] + rng.gauss(0, 0.5)
        facts = [{"kind": "reading", "fieldId": "f01", "value": reading, "minute": to_min("17:00")}]
        plan = planner.build_plan(inputs_for(demo, forecast, priors, facts))
        order = [t["fieldId"] for t in plan["turns"]]
        value, _ = saved_by(order, truth, segments)
        totals["paali"][0] += value
        totals["paali"][1] += len(order)

        rota = ids[night % 12:] + ids[:night % 12]
        rota_value, rota_turns = saved_by(rota, truth, segments)
        totals["rota"][0] += rota_value
        totals["rota"][1] += rota_turns
        rota_wins += rota_value > value

        crowd = ids[:]
        rng.shuffle(crowd)
        totals["wake_everyone"][0] += saved_by(crowd, truth, segments)[0]
        totals["wake_everyone"][1] += len(ids)

        jobs = [planner.Job(fid, i["minutes"], powered_between(segments, i["deadline"]), i["value"])
                for fid, i in truth.items() if i["status"] == "SAVABLE"]
        best, best_value = planner.schedule(jobs)
        totals["perfect_knowledge"][0] += best_value
        totals["perfect_knowledge"][1] += len(best)

    print(f"{NIGHTS} simulated nights, seed {SEED}")
    print(f"{'method':<20}{'rupees saved / night':>22}{'farmers woken / night':>24}")
    for name, (value, woken) in totals.items():
        print(f"{name:<20}{value / NIGHTS:>22,.0f}{woken / NIGHTS:>24.1f}")
    print(f"nights where the fixed rota saved more than Paali: {rota_wins} of {NIGHTS}")

    # Do morning yes/no answers move the offsets towards the truth?
    truth_offset = {fid: rng.gauss(2.0, 1.2) for fid in ids}
    probs = {fid: offsets.prior() for fid in ids}
    coldest_forecast = min(t for _, t in forecast)

    def error():
        return sum(abs(offsets.mean(probs[f]) - truth_offset[f]) for f in ids) / len(ids)

    print("\nmean offset error (C) after N mornings of yes/no answers")
    print(f"  0 mornings: {error():.2f}")
    for morning in range(1, 31):
        coldest = coldest_forecast - rng.uniform(0.0, 5.5)
        for fid in ids:
            leaf = coldest - truth_offset[fid] + rng.gauss(0, 1.0)
            probs[fid] = offsets.update_frost(probs[fid], leaf <= 0, coldest)
        if morning in (5, 10, 30):
            print(f"  {morning} mornings: {error():.2f}")


if __name__ == "__main__":
    main()
