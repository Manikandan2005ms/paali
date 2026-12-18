"""HTTP API (API Gateway HTTP API, payload format 2.0).

Reads are public. Every write needs the x-paali-key header and an
idempotency key, then goes onto the FIFO queue (or runs at once if no queue is
configured, as in local development).
"""

import hmac
import json
import os
import re
from datetime import date

from paali.aws import build_app, enqueue
from paali.service import DATA_DIR, Rejected

SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TURN_ACTIONS = {"accept", "decline", "start", "finish"}
_app = None


class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def app():
    global _app
    if _app is None:
        _app = build_app()
    return _app


def _reply(status, body):
    return {"statusCode": status, "headers": {"content-type": "application/json"}, "body": json.dumps(body)}


def _check_key(headers):
    expected = os.environ.get("CAPTAIN_KEY", "")
    given = headers.get("x-paali-key", "")
    if not expected or not hmac.compare_digest(expected.encode(), given.encode()):
        raise HttpError(401, "missing or wrong x-paali-key")


def _body(event):
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        raise HttpError(400, "body is not valid JSON")
    if not isinstance(body, dict):
        raise HttpError(400, "body must be a JSON object")
    return body


def _ids(group_id, night_date):
    if not SAFE_ID.match(group_id or ""):
        raise HttpError(400, "bad group id")
    try:
        date.fromisoformat(night_date)
    except (TypeError, ValueError):
        raise HttpError(400, "date must be YYYY-MM-DD")
    return group_id, night_date


def _timeline():
    return json.loads((DATA_DIR / "replay_timeline.json").read_text(encoding="utf-8"))


def _submit(command):
    if os.environ.get("COMMAND_QUEUE_URL"):
        enqueue(command)
        return _reply(202, {"status": "queued"})
    result = app().handle(command)
    return _reply(409 if result["status"] == "rejected" else 200, result)


def handler(event, context=None):
    try:
        return _route(event)
    except HttpError as error:
        return _reply(error.status, {"error": str(error)})
    except Rejected as error:
        return _reply(409, {"error": str(error)})


def _route(event):
    method = event["requestContext"]["http"]["method"]
    parts = [p for p in event.get("rawPath", "").split("/") if p]
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

    if method == "OPTIONS":
        return {"statusCode": 204}
    if method == "GET":
        if parts == ["health"]:
            return _reply(200, {"ok": True})
        if parts == ["replays", "timeline"]:
            return _reply(200, _timeline())
        if len(parts) == 3 and parts[0] == "nights":
            view = app().view(*_ids(parts[1], parts[2]))
            return _reply(200, view) if view else _reply(404, {"error": "no such night"})
        raise HttpError(404, "not found")

    if method != "POST":
        raise HttpError(405, "method not allowed")
    _check_key(headers)
    body = _body(event)
    key = headers.get("idempotency-key") or body.pop("key", None)
    body.pop("key", None)
    if not isinstance(key, str) or not SAFE_ID.match(key):
        raise HttpError(400, "send an idempotency-key header (1-40 letters, digits, _ or -)")

    if parts == ["groups"]:
        group, farmers = body.get("group") or {}, body.get("farmers") or []
        needed = ("groupId", "name", "pumpFlowLps", "waterDepthMm", "powerWindows", "captainFarmerId")
        if not all(k in group for k in needed) or not SAFE_ID.match(str(group.get("groupId", ""))):
            raise HttpError(400, f"group needs {', '.join(needed)}")
        app().create_group(group, farmers[:20])
        return _reply(200, {"status": "ok"})

    if len(parts) == 3 and parts[0] == "groups" and parts[2] == "fields":
        needed = ("fieldId", "farmerId", "areaAcres", "crop", "stage")
        if not all(k in body for k in needed) or not SAFE_ID.match(str(body.get("fieldId", ""))):
            raise HttpError(400, f"field needs {', '.join(needed)}")
        app().add_field(parts[1], body)
        return _reply(200, {"status": "ok"})

    if parts == ["replays"]:
        if body.get("action") == "reset":
            return _submit({"type": "reset_demo", "key": key, "groupId": "demo"})
        if body.get("action") == "step":
            steps, index = _timeline()["steps"], body.get("index")
            if not isinstance(index, int) or not 0 <= index < len(steps):
                raise HttpError(400, f"index must be 0 to {len(steps) - 1}")
            step = {k: v for k, v in steps[index].items() if k != "label"}
            return _submit({**step, "key": key, "groupId": _timeline()["groupId"], "date": _timeline()["date"]})
        raise HttpError(400, "action must be reset or step")

    if len(parts) == 4 and parts[0] == "nights":
        group_id, night_date = _ids(parts[1], parts[2])
        action = parts[3]
        if action == "value-of-asking":
            return _reply(200, {"results": app().value_of_asking(group_id, night_date, body.get("unknowns") or [])})
        kinds = {"approve": "approve", "facts": "fact", "frost-reports": "frost_report", "close": "close_night"}
        if action == "events":
            if body.get("type") != "power_cut":
                raise HttpError(400, "only power_cut events are supported")
            kind = "power_cut"
        elif action in kinds:
            kind = kinds[action]
        else:
            raise HttpError(404, "not found")
        fields = {k: v for k, v in body.items() if k != "type"}
        return _submit({**fields, "type": kind, "key": key, "groupId": group_id, "date": night_date})

    if len(parts) == 3 and parts[0] == "turns" and parts[2] in TURN_ACTIONS:
        pieces = parts[1].split("~")
        if len(pieces) != 3:
            raise HttpError(400, "bad turn id")
        group_id, night_date = _ids(pieces[0], pieces[1])
        fields = {k: v for k, v in body.items() if k in ("at", "farmerId")}
        return _submit({**fields, "type": f"turn_{parts[2]}", "key": key,
                        "groupId": group_id, "date": night_date, "fieldId": pieces[2]})

    raise HttpError(404, "not found")
