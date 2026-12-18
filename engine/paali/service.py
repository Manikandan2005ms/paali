"""Commands, replanning and the night shift.

Every change is a command with an idempotency key. A command writes its facts in
one transaction, then the plan is rebuilt from what is stored. Replanning is safe
to repeat, so a retried or duplicated command can never leave a half-done night.
"""

import json
import time
import uuid
from pathlib import Path

from . import config, messages, offsets, planner, turns as T
from .clock import evening_date, now_ist, to_hhmm, to_min
from .forecast import fetch_night
from .store import Conflict, Put

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
IDEMPOTENCY_DAYS = 3
RETRIES = 6
STAGES = set(config.STAGE_FACTOR)
CROPS = set(config.DAMAGE_C)


class Rejected(Exception):
    """A command that is not allowed. It is recorded, never retried."""


def _group_pk(group_id):
    return f"GROUP#{group_id}"


def _night_pk(group_id, night_date):
    return f"NIGHT#{group_id}#{night_date}"


def _plan_sk(version):
    return f"PLAN#{version:04d}"


def _number(cmd, key, low, high):
    value = cmd.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise Rejected(f"{key} must be a number from {low} to {high}")
    return value


class Night:
    """Everything stored about one group and one night, read in two queries."""

    def __init__(self, store, group_id, night_date):
        self.group_id, self.date = group_id, night_date
        self.pk = _night_pk(group_id, night_date)
        group_items = store.query(_group_pk(group_id))
        night_items = store.query(self.pk)
        self.group = next((i.data for i in group_items if i.sk == "PROFILE"), None)
        if self.group is None:
            raise Rejected(f"unknown group {group_id}")
        self.farmers = {i.data["farmerId"]: i for i in group_items if i.sk.startswith("FARMER#")}
        self.fields = {i.data["fieldId"]: i for i in group_items if i.sk.startswith("FIELD#")}
        self.head = next((i for i in night_items if i.sk == "HEAD"), None)
        self.plans = {i.data["version"]: i.data for i in night_items if i.sk.startswith("PLAN#")}
        self.turns = {i.data["fieldId"]: i for i in night_items if i.sk.startswith("TURN#")}
        self.facts = [i.data for i in night_items if i.sk.startswith("FACT#")]
        self.events = [i.data for i in night_items if i.sk.startswith("EVENT#")]
        self.frost = {i.data["fieldId"]: i.data for i in night_items if i.sk.startswith("FROST#")}

    @property
    def plan(self):
        return self.plans.get(self.head.data["version"]) if self.head else None

    @property
    def approved(self):
        return self.plans.get(self.head.data.get("approvedVersion")) if self.head else None

    def turn_states(self):
        return {fid: item.data["state"] for fid, item in self.turns.items()}

    def inputs(self, now):
        head = self.head.data
        return {
            "date": self.date,
            "group": self.group,
            "fields": [self.fields[k].data for k in sorted(self.fields)],
            "farmers": {k: v.data for k, v in self.farmers.items()},
            "forecast": [(to_min(p["time"]), p["tempC"]) for p in head["forecast"]],
            "facts": self.facts,
            "turns": {k: v.data for k, v in self.turns.items()},
            "outages": [tuple(o) for o in head["outages"]],
            "now": now,
        }


class Paali:
    def __init__(self, store, calls=None, reply_timeout=config.REPLY_TIMEOUT_SECONDS):
        self.store = store
        self.calls = calls               # Step Functions wrapper, or None when running locally
        self.reply_timeout = reply_timeout

    # ------------------------------------------------------------ entry point

    def handle(self, cmd):
        kind, key = cmd.get("type"), cmd.get("key")
        if not kind or not key:
            return {"status": "rejected", "reason": "type and key are required"}
        idem_key = f"IDEMP#{key}"
        try:
            if kind == "reset_demo":
                return self.reset_demo(key)
            if kind == "check_forecast":
                return self.check_forecasts()
            handler = getattr(self, f"_cmd_{kind}", None)
            if handler is None:
                raise Rejected(f"unknown command {kind}")
            group_id, night_date = cmd.get("groupId"), cmd.get("date")
            status, after = "ok", []
            if self.store.get(idem_key, idem_key):
                status = "duplicate"
            else:
                for _ in range(RETRIES):
                    night = Night(self.store, group_id, night_date)
                    if night.head is None:
                        raise Rejected("no night has been opened for that date")
                    at = self._time_of(night, cmd)
                    puts, after = handler(night, cmd, at)
                    idem = Put(idem_key, idem_key, {}, rev=0, ttl=int(time.time()) + IDEMPOTENCY_DAYS * 86400)
                    try:
                        self.store.transact([idem, self._event(night, kind, at, cmd), *puts])
                        break
                    except Conflict as conflict:
                        after = []
                        if 0 in conflict.failed:
                            status = "duplicate"
                            break
                else:
                    raise RuntimeError("too many conflicting writes")
        except Rejected as error:
            return {"status": "rejected", "reason": str(error)}
        except ValueError as error:
            return {"status": "rejected", "reason": str(error)}

        for action in after:
            action()
        self.replan(group_id, night_date, cmd.get("at") if status == "ok" else None)
        self.sync_calls(group_id, night_date)
        return {"status": status}

    def _time_of(self, night, cmd):
        if cmd.get("at"):
            return to_hhmm(to_min(cmd["at"]))
        if night.head.data["mode"] == "live":
            return now_ist().strftime("%H:%M")
        return night.head.data["now"]

    def _event(self, night, kind, at, cmd):
        detail = {k: v for k, v in cmd.items() if k not in ("type", "key", "groupId", "date", "at")}
        sk = f"EVENT#{time.time_ns():020d}#{uuid.uuid4().hex[:4]}"
        return Put(night.pk, sk, {"type": kind, "at": at, "detail": detail}, rev=0)

    # ------------------------------------------------------------ helpers

    def _field(self, night, cmd):
        """The command's field. '@next' and '@active' are used by the replay."""
        fid = cmd.get("fieldId")
        if fid in ("@next", "@active"):
            wanted = (T.CALLED,) if fid == "@next" else (T.WATERING, T.ACCEPTED)
            approved = night.approved or {"turns": []}
            fid = next(
                (t["fieldId"] for t in approved["turns"] if night.turn_states().get(t["fieldId"]) in wanted), None
            )
        if fid not in night.fields:
            raise Rejected("no such field or turn right now")
        return night.fields[fid]

    def _owner_check(self, night, field, cmd, allow_buddy=False):
        """A farmer may change only their own field. No farmerId means the captain's key was used."""
        sender = cmd.get("farmerId")
        if sender is None:
            return
        owner = field.data["farmerId"]
        allowed = {owner, night.group.get("captainFarmerId")}
        if allow_buddy:
            allowed.add(night.farmers[owner].data.get("buddyFarmerId") if owner in night.farmers else None)
        if sender not in allowed:
            raise Rejected("you can only change your own field")

    def _turn(self, night, field_id):
        item = night.turns.get(field_id)
        if item is None:
            raise Rejected("that field has no turn tonight")
        return item

    def _moved(self, item, state, **changes):
        try:
            T.move(item.data["state"], state)
        except T.IllegalMove as error:
            raise Rejected(str(error)) from error
        return Put(item.pk, item.sk, {**item.data, **changes, "state": state}, rev=item.rev)

    def _release_pump(self, night, field_id):
        lease = self.store.get(f"PUMP#{night.group_id}", "LEASE")
        if lease and lease.data.get("holder") == field_id:
            return [Put(lease.pk, lease.sk, {**lease.data, "holder": None}, rev=lease.rev)]
        return []

    def _reply(self, token, answer):
        if token and self.calls:
            return [lambda: self.calls.reply(token, answer)]
        return []

    # ------------------------------------------------------------ commands

    def _cmd_fact(self, night, cmd, at):
        field = self._field(night, cmd)
        self._owner_check(night, field, cmd)
        kind, source = cmd.get("kind"), cmd.get("source", "voice")
        quote = str(cmd.get("quote") or "").strip()[:300]
        if source == "voice" and not quote:
            raise Rejected("a fact from a voice note must quote the farmer's words")
        if kind == "reading":
            value = _number(cmd, "value", -15, 45)
        elif kind == "last_watered":
            value = _number(cmd, "value", 0, 60)
        elif kind == "stage" and cmd.get("value") in STAGES:
            value = cmd["value"]
        elif kind == "crop" and cmd.get("value") in CROPS:
            value = cmd["value"]
        else:
            raise Rejected("unknown fact or value")
        fact = {
            "kind": kind, "fieldId": field.data["fieldId"], "farmerId": field.data["farmerId"],
            "value": value, "minute": to_min(at), "quote": quote, "source": source,
            "confidence": cmd.get("confidence"),
        }
        return [Put(night.pk, f"FACT#{time.time_ns():020d}", fact, rev=0)], []

    def _cmd_approve(self, night, cmd, at):
        head = night.head
        version = head.data["version"] if cmd.get("version") == "head" else cmd.get("version")
        if version != head.data["version"]:
            raise Rejected("the plan has changed, look at it again")
        return [Put(head.pk, head.sk, {**head.data, "approvedVersion": version, "now": at}, rev=head.rev)], []

    def _cmd_turn_accept(self, night, cmd, at):
        field = self._field(night, cmd)
        self._owner_check(night, field, cmd, allow_buddy=True)
        item = self._turn(night, field.data["fieldId"])
        put = self._moved(item, T.ACCEPTED, taskToken=None)
        return [put], self._reply(item.data.get("taskToken"), "accept")

    def _cmd_turn_decline(self, night, cmd, at):
        field = self._field(night, cmd)
        self._owner_check(night, field, cmd, allow_buddy=True)
        item = self._turn(night, field.data["fieldId"])
        put = self._moved(item, T.DECLINED, taskToken=None)
        return [put], self._reply(item.data.get("taskToken"), "decline")

    def _cmd_turn_no_reply(self, night, cmd, at):
        field = self._field(night, cmd)
        item = self._turn(night, field.data["fieldId"])
        return [self._moved(item, T.NO_REPLY, taskToken=None)], []

    def _cmd_turn_start(self, night, cmd, at):
        field = self._field(night, cmd)
        self._owner_check(night, field, cmd, allow_buddy=True)
        fid = field.data["fieldId"]
        put = self._moved(self._turn(night, fid), T.WATERING, startedAt=to_min(at))
        lease = self.store.get(f"PUMP#{night.group_id}", "LEASE")
        holder = lease.data.get("holder") if lease else None
        if holder not in (None, fid):
            raise Rejected("the pump is in use")
        fence = (lease.data["fence"] if lease else 0) + 1
        put.data["fence"] = fence
        claim = Put(f"PUMP#{night.group_id}", "LEASE", {"holder": fid, "fence": fence},
                    rev=lease.rev if lease else 0)
        return [put, claim], []

    def _cmd_turn_finish(self, night, cmd, at):
        field = self._field(night, cmd)
        self._owner_check(night, field, cmd, allow_buddy=True)
        fid = field.data["fieldId"]
        item = self._turn(night, fid)
        watered = item.data.get("wateredMinutes", 0) + max(0, to_min(at) - item.data.get("startedAt", to_min(at)))
        put = self._moved(item, T.DONE, wateredMinutes=watered)
        updated = Put(field.pk, field.sk, {**field.data, "lastWateredOn": night.date}, rev=field.rev)
        return [put, updated, *self._release_pump(night, fid)], []

    def _cmd_power_cut(self, night, cmd, at):
        length = int(_number(cmd, "minutes", 1, 720))
        start = to_min(at)
        head = night.head
        data = {**head.data, "outages": head.data["outages"] + [[start, start + length]], "now": at}
        puts = [Put(head.pk, head.sk, data, rev=head.rev)]
        for fid, item in night.turns.items():
            if item.data["state"] == T.WATERING:
                watered = item.data.get("wateredMinutes", 0) + max(0, start - item.data["startedAt"])
                puts.append(self._moved(item, T.INTERRUPTED, wateredMinutes=watered))
                puts.extend(self._release_pump(night, fid))
        return puts, []

    def _cmd_frost_report(self, night, cmd, at):
        field = self._field(night, cmd)
        self._owner_check(night, field, cmd)
        frost_seen = cmd.get("frost")
        if not isinstance(frost_seen, bool):
            raise Rejected("frost must be true or false")
        fid = field.data["fieldId"]
        if fid in night.frost:
            raise Rejected("that field already has an answer for this morning")
        inputs = night.inputs(to_min(night.head.data["forecast"][0]["time"]))
        coldest = min(t for _, t in inputs["forecast"]) - planner.correction_for(inputs)
        before = field.data["offsetProbs"]
        after = offsets.update_frost(before, frost_seen, coldest)
        updated = {**field.data, "offsetProbs": after,
                   "offsetMean": round(offsets.mean(after), 2), "offsetSd": round(offsets.spread(after), 2)}
        report = {
            "fieldId": fid, "farmerId": field.data["farmerId"], "frost": frost_seen, "at": at,
            "predictedLeafC": round(coldest - offsets.mean(before), 1),
            "offsetBefore": round(offsets.mean(before), 2), "offsetAfter": round(offsets.mean(after), 2),
        }
        return [Put(night.pk, f"FROST#{fid}", report, rev=0),
                Put(field.pk, field.sk, updated, rev=field.rev)], []

    def _cmd_close_night(self, night, cmd, at):
        plan = night.plan
        states = night.turn_states()
        puts = []
        at_risk = [f["fieldId"] for f in plan["fields"] if f["status"] in ("SAVABLE", "BEYOND", "DONE")]
        for fid in at_risk:
            farmer = night.farmers[night.fields[fid].data["farmerId"]].data
            puts.append(self._outbox(night, farmer, *messages.frost_question(farmer, fid)))
        for fid in plan["dropped"]:                       # lost out tonight: boost next time
            item = night.farmers[night.fields[fid].data["farmerId"]]
            puts.append(Put(item.pk, item.sk, {**item.data, "fairness": item.data.get("fairness", 0) + 1},
                            rev=item.rev))
        captain = night.farmers[night.group["captainFarmerId"]].data
        watered = sum(1 for s in states.values() if s == T.DONE)
        silent = sum(1 for s in states.values() if s == T.NO_REPLY)
        puts.append(self._outbox(night, captain, *messages.receipt(plan, watered, silent)))
        return puts, []

    def _outbox(self, night, farmer, text, buttons):
        """Messages are stored with the change; a stream consumer sends them."""
        data = {"farmerId": farmer["farmerId"], "chatId": farmer.get("chatId"), "text": text,
                "buttons": buttons, "groupId": night.group_id, "date": night.date}
        return Put(night.pk, f"OUTBOX#{time.time_ns():020d}#{uuid.uuid4().hex[:4]}", data, rev=0)

    # ------------------------------------------------------------ replanning

    def replan(self, group_id, night_date, now=None):
        for _ in range(RETRIES):
            night = Night(self.store, group_id, night_date)
            head = night.head
            now_text = now
            if not now_text:
                now_text = now_ist().strftime("%H:%M") if head.data["mode"] == "live" else head.data["now"]
            power_ends = max(to_min(end) for _, end in night.group["powerWindows"])
            if night.plan is not None and to_min(now_text) >= power_ends:
                # The pump's night is over: keep the last plan for the morning.
                if head.data["now"] != now_text:
                    try:
                        self.store.transact([Put(head.pk, head.sk, {**head.data, "now": now_text}, rev=head.rev)])
                    except Conflict:
                        continue
                return night.plan
            plan = planner.build_plan(night.inputs(to_min(now_text)))
            approved = night.approved
            needs = planner.needs_captain(approved, plan, night.turn_states())
            current = night.plan
            unchanged = (current is not None
                         and planner.fingerprint(current) == planner.fingerprint(plan)
                         and head.data["needsCaptain"] == needs)
            data = {**head.data, "now": now_text, "needsCaptain": needs}
            puts = []
            if not unchanged:
                version = head.data["version"] + 1
                plan["version"] = version
                data["version"] = version
                if approved is not None and not needs:
                    data["approvedVersion"] = version
                puts.append(Put(night.pk, _plan_sk(version), plan, rev=0))
                if needs and plan["turns"] and not head.data["needsCaptain"]:
                    captain = night.farmers[night.group["captainFarmerId"]].data
                    puts.append(self._outbox(night, captain, *messages.captain_plan(plan, changed=approved is not None)))
            puts.extend(self._turn_changes(night, plan, approved if needs else None))
            if data == head.data and not puts:
                return current
            puts.insert(0, Put(head.pk, head.sk, data, rev=head.rev))
            try:
                self.store.transact(puts)
                return plan if not unchanged else current
            except Conflict:
                continue
        raise RuntimeError("could not save the plan")

    def _turn_changes(self, night, plan, keep):
        planned = {t["fieldId"]: t for t in plan["turns"]}
        kept = {t["fieldId"] for t in keep["turns"]} if keep else set()
        puts = []
        for fid, turn in planned.items():
            item = night.turns.get(fid)
            if item is None:
                data = {"turnId": turn["turnId"], "fieldId": fid, "farmerId": turn["farmerId"],
                        "state": T.PLANNED, "wateredMinutes": 0}
                puts.append(Put(night.pk, f"TURN#{fid}", data, rev=0))
            elif item.data["state"] == T.CANCELLED:
                puts.append(self._moved(item, T.PLANNED))
        for fid, item in night.turns.items():
            if item.data["state"] in (T.PLANNED, T.CALLED, T.INTERRUPTED) and fid not in planned and fid not in kept:
                puts.append(self._moved(item, T.CANCELLED))
        return puts

    # ------------------------------------------------------------ night shift

    def sync_calls(self, group_id, night_date):
        """Keep exactly one outstanding wake-up: the next turn of the approved plan."""
        night = Night(self.store, group_id, night_date)
        approved = night.approved
        if approved is None:
            return
        states = night.turn_states()
        current = {t["fieldId"]: t for t in night.plan["turns"]}
        # The approved plan gives the order. An interrupted turn that no longer fits is not woken again.
        queue = [t for t in approved["turns"]
                 if states.get(t["fieldId"]) not in T.FINISHED | {T.CANCELLED, None}
                 and not (states[t["fieldId"]] == T.INTERRUPTED and t["fieldId"] not in current)]
        desired = None
        if queue and not any(s in (T.ACCEPTED, T.WATERING) for s in states.values()):
            desired = next((t for t in queue if states[t["fieldId"]] == T.CALLED), queue[0])
        pending = night.head.data.get("pendingCall")
        if pending and desired and pending["fieldId"] == desired["fieldId"]:
            # An interrupted turn needs one fresh call; otherwise the outstanding one stands.
            if states[desired["fieldId"]] != T.INTERRUPTED or pending.get("forState") == T.INTERRUPTED:
                return
        if pending and self.calls and pending.get("executionArn"):
            self.calls.stop(pending["executionArn"])
        new_pending = None
        if desired and states[desired["fieldId"]] in (T.PLANNED, T.INTERRUPTED):
            new_pending = {"fieldId": desired["fieldId"], "executionArn": None,
                           "forState": states[desired["fieldId"]]}
            if self.calls:
                wait = 0
                if night.head.data["mode"] == "live":
                    start = current.get(desired["fieldId"], desired)["start"]
                    lead = to_min(start) - config.CALL_LEAD_MINUTES
                    wait = max(0, (lead - to_min(now_ist().strftime("%H:%M"))) * 60)
                new_pending["executionArn"] = self.calls.start({
                    "groupId": group_id, "date": night_date, "fieldId": desired["fieldId"],
                    "waitSeconds": wait, "replyTimeoutSeconds": self.reply_timeout,
                })
        if new_pending != pending:
            head = self.store.get(night.pk, "HEAD")
            try:
                self.store.transact([Put(head.pk, head.sk, {**head.data, "pendingCall": new_pending}, rev=head.rev)])
            except Conflict:
                if new_pending and self.calls:
                    self.calls.stop(new_pending["executionArn"])
                return self.sync_calls(group_id, night_date)
        if new_pending and not self.calls:
            self.record_call(group_id, night_date, new_pending["fieldId"], None, "farmer")

    def record_call(self, group_id, night_date, field_id, token, who):
        """Mark the turn CALLED and queue the message. False if the call is no longer wanted."""
        for _ in range(RETRIES):
            night = Night(self.store, group_id, night_date)
            item = night.turns.get(field_id)
            approved = night.approved or {"turns": []}
            turn = next((t for t in approved["turns"] if t["fieldId"] == field_id), None)
            if item is None or turn is None or item.data["state"] not in (T.PLANNED, T.INTERRUPTED, T.CALLED):
                return False
            # The farmer hears the newest time and minutes, not the ones from approval.
            turn = next((t for t in night.plan["turns"] if t["fieldId"] == field_id), turn)
            farmer = night.farmers[turn["farmerId"]].data
            if who == "buddy":
                buddy = night.farmers.get(farmer.get("buddyFarmerId"))
                farmer = buddy.data if buddy else farmer
            try:
                self.store.transact([
                    self._moved(item, T.CALLED, taskToken=token, calledWho=farmer["farmerId"]),
                    self._outbox(night, farmer, *messages.call(farmer, turn, who)),
                ])
                return True
            except Conflict:
                continue
        raise RuntimeError("could not record the call")

    # ------------------------------------------------------------ opening a night

    def open_night(self, group_id, night_date, forecast, mode, run_id, now):
        head = {"version": 0, "approvedVersion": None, "needsCaptain": False, "mode": mode,
                "forecast": forecast, "outages": [], "now": now, "runId": run_id, "pendingCall": None}
        self.store.transact([Put(_night_pk(group_id, night_date), "HEAD", head, rev=0)])
        self.replan(group_id, night_date)

    def reset_demo(self, run_id):
        """Rebuild the demo group and the Churu night from the data files."""
        demo = json.loads((DATA_DIR / "demo_group.json").read_text(encoding="utf-8"))
        weather = json.loads((DATA_DIR / "churu_2023-01-13.json").read_text(encoding="utf-8"))
        group_id, night_date = demo["group"]["groupId"], weather["eveningDate"]
        existing = self.store.get(_night_pk(group_id, night_date), "HEAD")
        if existing and existing.data["runId"] == run_id:
            return {"status": "duplicate"}
        if existing and self.calls and (existing.data.get("pendingCall") or {}).get("executionArn"):
            self.calls.stop(existing.data["pendingCall"]["executionArn"])
        for pk in (_night_pk(group_id, night_date), _group_pk(group_id), f"PUMP#{group_id}"):
            self.store.delete_partition(pk)
        self.create_group(demo["group"], demo["farmers"])
        for field in demo["fields"]:
            self.add_field(group_id, field)
        self.open_night(group_id, night_date, weather["hourly"], "replay", run_id, "16:00")
        return {"status": "ok", "groupId": group_id, "date": night_date, "runId": run_id}

    def check_forecasts(self):
        """4 PM check: open tonight for every group that has a location."""
        now = now_ist()
        night_date, opened = evening_date(now), []
        for entry in self.store.query("GROUPS"):
            group = self.store.get(_group_pk(entry.data["groupId"]), "PROFILE").data
            if group.get("latitude") is None:
                continue
            if self.store.get(_night_pk(group["groupId"], night_date), "HEAD"):
                continue
            hourly = fetch_night(group["latitude"], group["longitude"], night_date)
            if hourly:
                self.open_night(group["groupId"], night_date, hourly, "live", uuid.uuid4().hex, now.strftime("%H:%M"))
                opened.append(group["groupId"])
        return {"status": "ok", "opened": opened}

    # ------------------------------------------------------------ set-up

    def create_group(self, group, farmers):
        gid = group["groupId"]
        puts = [Put("GROUPS", _group_pk(gid), {"groupId": gid}), Put(_group_pk(gid), "PROFILE", group)]
        for farmer in farmers:
            puts.append(Put(_group_pk(gid), f"FARMER#{farmer['farmerId']}", {"fairness": 0, **farmer}))
        self.store.transact(puts)

    def add_field(self, group_id, field):
        if field["crop"] not in CROPS or field["stage"] not in STAGES:
            raise Rejected("unknown crop or stage")
        probs = offsets.prior(field.get("offsetPriorC", config.OFFSET_PRIOR_MEAN_C))
        data = {**field, "offsetProbs": probs, "offsetMean": round(offsets.mean(probs), 2),
                "offsetSd": round(offsets.spread(probs), 2), "lastWateredOn": field.get("lastWateredOn")}
        self.store.transact([Put(_group_pk(group_id), f"FIELD#{field['fieldId']}", data)])

    # ------------------------------------------------------------ reads

    def view(self, group_id, night_date):
        night = Night(self.store, group_id, night_date)
        if night.head is None:
            return None
        head, plan = night.head.data, night.plan
        rows = []
        for row in plan["fields"]:
            field = night.fields[row["fieldId"]].data
            farmer = night.farmers[field["farmerId"]].data
            rows.append({
                **row, "farmerId": field["farmerId"], "farmerName": farmer["name"],
                "areaAcres": field["areaAcres"], "crop": field["crop"], "stage": field["stage"],
                "x": field.get("x"), "y": field.get("y"),
                "offsetMean": field["offsetMean"], "offsetSd": field["offsetSd"],
            })
        states = night.turn_states()
        lease = self.store.get(f"PUMP#{group_id}", "LEASE")
        return {
            "groupId": group_id, "date": night_date, "runId": head["runId"], "mode": head["mode"],
            "now": head["now"], "version": head["version"], "approvedVersion": head["approvedVersion"],
            "needsCaptain": head["needsCaptain"], "correctionC": plan["correctionC"],
            "forecastMinC": min(p["tempC"] for p in head["forecast"]),
            "forecast": head["forecast"],
            "group": {k: night.group[k] for k in ("name", "pumpFlowLps", "waterDepthMm", "powerWindows")},
            "headline": plan["headline"],
            "fields": rows,
            "turns": [{**t, "state": states.get(t["fieldId"], T.PLANNED)} for t in plan["turns"]],
            "allTurns": [{"fieldId": fid, "state": s} for fid, s in sorted(states.items())],
            "dropped": plan["dropped"],
            "outages": [{"from": to_hhmm(a), "to": to_hhmm(b)} for a, b in head["outages"]],
            "pump": {"holder": lease.data.get("holder"), "fence": lease.data["fence"]} if lease else None,
            "frostReports": list(night.frost.values()),
            "events": [{"type": e["type"], "at": e["at"], "detail": e["detail"]} for e in night.events],
        }

    def value_of_asking(self, group_id, night_date, unknowns):
        night = Night(self.store, group_id, night_date)
        if night.head is None:
            raise Rejected("no night has been opened for that date")
        inputs = night.inputs(to_min(night.head.data["now"]))
        results = []
        for unknown in unknowns[:40]:
            if unknown.get("kind") not in planner.ANSWERS or unknown.get("fieldId") not in night.fields:
                raise Rejected("each unknown needs a known fieldId and kind")
            results.append(planner.value_of_asking(inputs, unknown))
        return sorted(results, key=lambda r: (-r["gainRupees"], r["fieldId"], r["kind"]))
