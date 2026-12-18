"""The whole night against a simulated DynamoDB (moto)."""

import json
import os
import unittest
from unittest import mock

import boto3
from moto import mock_aws

from paali.service import DATA_DIR, Paali
from paali.store import Conflict, Put, Store

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing"})

DATE = "2023-01-13"
TIMELINE = json.loads((DATA_DIR / "replay_timeline.json").read_text(encoding="utf-8"))["steps"]


def make_table(name="paali-test"):
    boto3.client("dynamodb").create_table(
        TableName=name, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in ("PK", "SK")],
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}])
    return name


class FakeCalls:
    def __init__(self):
        self.started, self.stopped, self.replies = [], [], []

    def start(self, turn):
        self.started.append(turn)
        return f"arn:{len(self.started)}"

    def stop(self, arn):
        self.stopped.append(arn)

    def reply(self, token, answer):
        self.replies.append((token, answer))


class Base(unittest.TestCase):
    def setUp(self):
        self.aws = mock_aws()
        self.aws.start()
        self.store = Store(make_table())
        self.app = Paali(self.store)
        self.app.handle({"type": "reset_demo", "key": "run-1", "groupId": "demo"})

    def tearDown(self):
        self.aws.stop()

    def step(self, index, key=None):
        step = {k: v for k, v in TIMELINE[index].items() if k != "label"}
        return self.app.handle({**step, "key": key or f"s{index}", "groupId": "demo", "date": DATE})

    def play(self, upto):
        for i in range(upto):
            result = self.step(i)
            self.assertEqual(result["status"], "ok", (i, TIMELINE[i]["label"], result))

    def view(self):
        return self.app.view("demo", DATE)

    def state(self, field_id):
        return next((t["state"] for t in self.view()["allTurns"] if t["fieldId"] == field_id), None)

    def shift(self):
        return [t["fieldId"] for t in self.view()["turns"]]


class ReplayNight(Base):
    def test_forecast_alone_says_everyone_sleeps(self):
        view = self.view()
        self.assertEqual({f["status"] for f in view["fields"]}, {"SAFE"})
        self.assertEqual(view["headline"]["onShift"], 0)
        self.assertFalse(view["needsCaptain"])

    def test_one_reading_changes_the_night(self):
        self.play(1)
        view = self.view()
        changed = [f["fieldId"] for f in view["fields"] if f["status"] != "SAFE"]
        self.assertEqual(len(changed), 5)
        self.assertEqual(view["headline"]["onShift"], 3)
        self.assertEqual(view["headline"]["canSleep"], 9)
        self.assertEqual(view["headline"]["beyondSaving"], 1)
        self.assertTrue(view["needsCaptain"])
        self.assertEqual(view["allTurns"][0]["state"], "PLANNED")   # nobody is woken before approval

    def test_approval_wakes_only_the_first(self):
        self.play(2)
        states = [t["state"] for t in self.view()["turns"]]
        self.assertEqual(states, ["CALLED", "PLANNED", "PLANNED"])

    def test_power_cut_replans_and_asks_the_captain(self):
        self.play(7)
        before = self.shift()
        self.step(7)
        view = self.view()
        self.assertTrue(view["needsCaptain"])
        self.assertIn(before[0], view["dropped"])              # the half-watered field
        self.assertIsNone(view["pump"]["holder"])
        calls = [m.data["text"] for m in self.store.query("NIGHT#demo#" + DATE, "OUTBOX#")
                 if m.data["farmerId"] == "k09"]
        self.assertEqual(len(calls), 1)                        # the next farmer, not the dropped one
        self.assertIn("03:10", calls[0])                       # with the new time
        self.step(8)
        view = self.view()
        self.assertFalse(view["needsCaptain"])
        self.assertEqual(self.state(before[0]), "CANCELLED")
        self.assertEqual(view["turns"][0]["state"], "CALLED")
        self.assertEqual(view["turns"][0]["start"], "03:10")    # when the power is back

    def test_whole_night_and_morning_learning(self):
        offsets_before = {f["fieldId"]: f["offsetMean"] for f in self.view()["fields"]}
        self.play(len(TIMELINE))
        view = self.view()
        done = [t for t in view["allTurns"] if t["state"] == "DONE"]
        self.assertEqual(len(done), 2)
        after = {f["fieldId"]: f["offsetMean"] for f in view["fields"]}
        self.assertGreater(after["f11"], offsets_before["f11"])
        self.assertLess(after["f02"], offsets_before["f02"])
        self.assertEqual(len(view["frostReports"]), 3)
        self.assertEqual(len(self.store.query("NIGHT#demo#" + DATE, "OUTBOX#")) > 5, True)

    def test_reset_makes_it_repeatable(self):
        self.play(len(TIMELINE))
        first = [(f["fieldId"], f["status"]) for f in self.view()["fields"]]
        self.app.handle({"type": "reset_demo", "key": "run-2", "groupId": "demo"})
        self.assertEqual(self.view()["headline"]["onShift"], 0)
        for i in range(len(TIMELINE)):
            self.assertEqual(self.step(i, key=f"again-{i}")["status"], "ok", i)
        self.assertEqual([(f["fieldId"], f["status"]) for f in self.view()["fields"]], first)


class Safety(Base):
    def test_same_message_twice_changes_nothing(self):
        self.play(1)
        events, version = len(self.view()["events"]), self.view()["version"]
        self.assertEqual(self.step(0)["status"], "duplicate")
        self.assertEqual((len(self.view()["events"]), self.view()["version"]), (events, version))

    def test_two_claims_on_the_pump(self):
        self.play(3)
        first, second = self.shift()[0], self.shift()[1]
        self.assertEqual(self.step(3)["status"], "ok")
        result = self.app.handle({"type": "turn_start", "key": "rival", "groupId": "demo", "date": DATE,
                                  "fieldId": second, "at": "23:00"})
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.view()["pump"]["holder"], first)

    def test_stale_writer_loses_the_race(self):
        self.store.transact([Put("PUMP#x", "LEASE", {"holder": None, "fence": 0}, rev=0)])
        lease = self.store.get("PUMP#x", "LEASE")
        self.store.transact([Put("PUMP#x", "LEASE", {"holder": "a", "fence": 1}, rev=lease.rev)])
        with self.assertRaises(Conflict):
            self.store.transact([Put("PUMP#x", "LEASE", {"holder": "b", "fence": 1}, rev=lease.rev)])

    def test_a_farmer_cannot_change_a_neighbours_field(self):
        result = self.app.handle({"type": "fact", "key": "x", "groupId": "demo", "date": DATE, "fieldId": "f02",
                                  "farmerId": "k05", "kind": "reading", "value": 9, "quote": "nau"})
        self.assertEqual(result["status"], "rejected")

    def test_a_voice_fact_needs_a_quote(self):
        result = self.app.handle({"type": "fact", "key": "y", "groupId": "demo", "date": DATE, "fieldId": "f01",
                                  "kind": "reading", "value": 9})
        self.assertEqual(result["status"], "rejected")

    def test_old_plan_cannot_be_approved(self):
        self.play(1)
        result = self.app.handle({"type": "approve", "key": "z", "groupId": "demo", "date": DATE, "version": 1})
        self.assertEqual(result["status"], "rejected")

    def test_asking_only_what_matters(self):
        results = self.app.value_of_asking("demo", DATE, [
            {"fieldId": "f01", "kind": "reading"}, {"fieldId": "f02", "kind": "stage"}])
        self.assertEqual(results[0]["kind"], "reading")
        self.assertTrue(results[0]["worthAsking"])
        self.assertFalse(results[1]["worthAsking"])


class StepFunctions(Base):
    def setUp(self):
        super().setUp()
        self.calls = FakeCalls()
        self.app.calls = self.calls

    def test_one_wake_up_at_a_time_and_no_reply_passes_on(self):
        self.play(2)
        self.assertEqual(len(self.calls.started), 1)
        first = self.calls.started[0]["fieldId"]
        self.assertTrue(self.app.record_call("demo", DATE, first, "token-1", "farmer"))
        self.assertTrue(self.app.record_call("demo", DATE, first, "token-2", "buddy"))
        self.app.handle({"type": "turn_no_reply", "key": "n1", "groupId": "demo", "date": DATE, "fieldId": first})
        self.assertEqual(self.state(first), "NO_REPLY")
        self.assertEqual(len(self.calls.started), 2)
        self.assertNotEqual(self.calls.started[1]["fieldId"], first)

    def test_accept_answers_the_waiting_execution(self):
        self.play(2)
        first = self.calls.started[0]["fieldId"]
        self.app.record_call("demo", DATE, first, "token-1", "farmer")
        self.assertEqual(self.step(2)["status"], "ok")
        self.assertIn(("token-1", "accept"), self.calls.replies)


class Api(Base):
    def setUp(self):
        super().setUp()
        from handlers import api
        api._app = self.app
        self.handler = api.handler
        patcher = mock.patch.dict(os.environ, {"CAPTAIN_KEY": "local-test-key"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, method, path, body=None, key="local-test-key", idem="req-1"):
        response = self.handler({
            "requestContext": {"http": {"method": method}}, "rawPath": path,
            "headers": {"x-paali-key": key, "idempotency-key": idem},
            "body": json.dumps(body) if body is not None else None})
        return response["statusCode"], json.loads(response.get("body") or "{}")

    def test_reads_are_open_and_writes_are_not(self):
        self.assertEqual(self.call("GET", f"/nights/demo/{DATE}", key="")[0], 200)
        self.assertEqual(self.call("POST", "/replays", {"action": "step", "index": 0}, key="wrong")[0], 401)

    def test_replay_and_turn_routes(self):
        self.assertEqual(self.call("POST", "/replays", {"action": "step", "index": 0}, idem="a")[0], 200)
        self.assertEqual(self.call("POST", f"/nights/demo/{DATE}/approve", {"version": "head"}, idem="b")[0], 200)
        turn = self.call("GET", f"/nights/demo/{DATE}")[1]["turns"][0]
        status, _ = self.call("POST", f"/turns/{turn['turnId']}/accept", {"at": "22:50"}, idem="c")
        self.assertEqual(status, 200)

    def test_bad_input_is_a_clear_error(self):
        self.assertEqual(self.call("POST", "/replays", {"action": "step", "index": 999})[0], 400)
        self.assertEqual(self.call("GET", "/nights/demo/yesterday")[0], 400)
        self.assertEqual(self.call("GET", "/nights/nobody/2023-01-13")[0], 409)


if __name__ == "__main__":
    unittest.main()
