"""Play the replay night in memory and print what happens. `--samples DIR` also writes sample JSON."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing"})

from moto import mock_aws  # noqa: E402

from paali.service import DATA_DIR, Paali  # noqa: E402
from paali.store import Store  # noqa: E402
from tests.test_flow import DATE, make_table  # noqa: E402


def main():
    samples = Path(sys.argv[sys.argv.index("--samples") + 1]) if "--samples" in sys.argv else None
    timeline = json.loads((DATA_DIR / "replay_timeline.json").read_text(encoding="utf-8"))["steps"]
    with mock_aws():
        store = Store(make_table())
        app = Paali(store)
        app.handle({"type": "reset_demo", "key": "show", "groupId": "demo"})
        snapshots = {}
        for i, step in enumerate([{"label": "4 PM forecast check"}] + timeline):
            if i:
                command = {k: v for k, v in step.items() if k != "label"}
                result = app.handle({**command, "key": f"show-{i}", "groupId": "demo", "date": DATE})
                if result["status"] != "ok":
                    print("   !!", result)
            view = app.view("demo", DATE)
            snapshots[i] = view
            head = view["headline"]
            print(f"\n[{view['now']}] {step['label']}")
            print(f"   v{view['version']} approved={view['approvedVersion']} needsCaptain={view['needsCaptain']} "
                  f"correction={view['correctionC']} onShift={head['onShift']} canSleep={head['canSleep']} "
                  f"beyond={head['beyondSaving']} noTime={head['noTime']}")
            print("   shift:", ", ".join(f"{t['fieldId']} {t['start']}-{t['end']} {t['state']}" for t in view["turns"]) or "-")
            if i == 1:
                for row in view["fields"]:
                    if row["status"] != "SAFE":
                        print(f"     {row['fieldId']} {row['farmerName']:<9} {row['crop']:<8} {row['status']:<8} "
                              f"leaf {row['minLeafC']:>5} freeze {row['freezeAt']} | {row['reason']}")
        outbox = [i.data for i in store.query(f"NIGHT#demo#{DATE}", "OUTBOX#")]
        print(f"\n{len(outbox)} messages queued:")
        for message in outbox:
            print("  ", message["farmerId"], message["text"])
        if samples:
            samples.mkdir(parents=True, exist_ok=True)
            view = snapshots[2]
            pick = {
                "night.json": view,
                "night_after_power_cut.json": snapshots[8],
                "field.json": view["fields"][0],
                "turn.json": view["turns"][0],
                "plan.json": {k: view[k] for k in ("groupId", "date", "version", "headline", "turns", "dropped")},
                "fact.json": {k: v for k, v in timeline[0].items() if k != "label"} | {"farmerId": "k01"},
                "event.json": {"type": "power_cut", "at": "02:00", "minutes": 70},
                "frost_report.json": {"fieldId": "f11", "farmerId": "k11", "frost": True},
                "message.json": outbox[1],
            }
            for name, body in pick.items():
                (samples / name).write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"\nwrote {len(pick)} sample files to {samples}")


if __name__ == "__main__":
    main()
