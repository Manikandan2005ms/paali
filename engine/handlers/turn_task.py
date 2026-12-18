"""The steps of one wake-up call, run by the Step Functions state machine."""

from paali.aws import Calls, build_app, enqueue

_app = None


def handler(event, context=None):
    global _app
    _app = _app or build_app()
    turn = event["turn"]
    if event["action"] == "call":
        called = _app.record_call(turn["groupId"], turn["date"], turn["fieldId"], event["taskToken"], event["who"])
        if not called:
            Calls("").reply(event["taskToken"], "stale")   # end the wait at once
        return {"called": called}
    # No reply from the farmer or the buddy: pass the turn on, in order with everything else.
    enqueue({
        "type": "turn_no_reply", "key": f"noreply-{event['executionName']}"[-128:],
        "groupId": turn["groupId"], "date": turn["date"], "fieldId": turn["fieldId"],
    })
    return {"queued": True}
