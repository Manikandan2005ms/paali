# Paali

On-call for frost. Works out which fields can still be saved, shares one tubewell between them, and wakes only the farmer whose turn it is.

Built during WeMakeDevs × AWS Winter Hacks, 17–20 December 2026.

## The problem

Watering a field before it freezes can save the crop. But when a group of farmers shares one tubewell, only one field can be watered at a time, and each field freezes at a different hour. A fixed rota ignores that, and waking everyone costs the whole group a night's sleep.

## What it does

- **Plans the night.** At 4 PM it fetches the forecast, sorts each field into safe, savable or beyond saving, and orders the pump's turns to save the most crop value. The group's captain approves the plan.
- **Wakes one farmer at a time.** The farmer whose turn is next gets a wake-up message. With no reply it goes to a buddy, then the turn passes on.
- **Replans when things change.** Thermometer readings, declined turns and power cuts all rebuild the plan.
- **Learns cold spots.** Each morning's yes/no frost answers improve the estimate of how much colder a field runs than the forecast.

In 500 simulated nights, Paali saved ₹15,322 of crop a night against ₹8,470 for a fixed rota, and woke 1.2 farmers a night against 2.3. The rota did better on 74 of those nights. Read the [limits](#limits-stated-plainly) before quoting these numbers. `python engine/scripts/compare.py` reproduces them.

## Where AWS fits

One HTTP API and four Lambda functions. SQS FIFO keeps each pump's events in order, Step Functions runs each wake-up, DynamoDB stores the plans, and its stream passes messages to the sender. EventBridge Scheduler starts the 4 PM check. All of it is in one SAM template, [`infra/template.yaml`](infra/template.yaml).

This repository holds the planning engine and the AWS setup. [`contracts.md`](contracts.md) describes the API for the web app and the bot.

## How it works

```
Web app / bot ──> API Gateway ──> Lambda (api) ──> SQS FIFO (one lane per pump) ──> Lambda (coordinator)
EventBridge Scheduler (4 PM) ─────────────────────────────────────────────────────> Lambda (coordinator)
coordinator ──> DynamoDB (plans, turns, facts, idempotency, pump lease)
coordinator ──> Step Functions (one wake-up per turn: farmer, then buddy, then pass on)
DynamoDB Streams ──> Lambda (outbox) ──> message sender
```

| Folder | What is in it |
|---|---|
| `engine/paali` | frost model, offset learning, scheduler, planner, turn states, storage, commands |
| `engine/handlers` | the four Lambda functions |
| `engine/data` | demo farm, weather for the replay, replay timeline |
| `engine/scripts` | local API, replay printout, comparison |
| `infra` | AWS SAM template |
| [`contracts.md`](contracts.md) | API and data shapes |

## Run it

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r engine/requirements-dev.txt     # Linux/macOS: .venv/bin/python
cd engine
../.venv/Scripts/python -m unittest discover -s tests -t .             # tests
../.venv/Scripts/python scripts/show_replay.py                         # the night, step by step
../.venv/Scripts/python scripts/local_server.py                        # API on http://localhost:8000
```

Deploy (from the repo root): `sam deploy --guided --template-file infra/template.yaml`

## Design decisions

- **Code decides, AI words it.** Frost triage and water order are plain, repeatable code. A farmer can ask why they lost a turn and get the same answer twice.
- **Exact scheduling.** One pump with per-field freezing deadlines is solved by dynamic programming in deadline order, O(n × T). Greedy by value fails (see `test_beats_greedy_by_value`).
- **Safe under retries.** Each command's idempotency key is written in the same transaction as its effect. Replanning is rebuilt from stored facts, so repeating it changes nothing.
- **Safe under races.** Every item carries a revision; the pump lease also carries a rising fencing number.
- **Ordering.** SQS FIFO with the group as message group: events for one pump are handled in order, different pumps in parallel.
- **Messages are not lost between saving and sending.** They are stored with the change and sent from DynamoDB Streams (outbox).

## Limits, stated plainly

- Every farm number (damage temperatures, watering effect, crop values) is an **assumption** in `engine/paali/config.py`, not agronomy advice.
- A thermometer reading taken in the evening is assumed to show the gap that holds all night. Untested.
- Water counts all or nothing: a half-watered field is not treated as partly saved.
- The farm, readings, replies and morning answers in the demo are simulated. The weather is real archived model output.
- Comparison numbers come from a simulation built on the same model, so they show the value of deciding well, not real-world accuracy.

## Failure notes

| Failure | What happens |
|---|---|
| Same message twice | ignored by idempotency key |
| No reply | buddy is called, then the turn passes on |
| Power cut | turn paused, watered minutes kept, night replanned, captain asked |
| Command fails 3 times | dead-letter queue and CloudWatch alarm |
| Weather service down at 4 PM | the coordinator retries, then the night is not opened |

## Credits

Weather data by [Open-Meteo](https://open-meteo.com/) (CC BY 4.0).
AI tools used: Claude Code (Anthropic).
