"""Takes commands off the FIFO queue (batch size 1), and runs the 4 PM check.

Rejected commands are logged and dropped. Unexpected errors are raised, so SQS
retries and then moves the message to the dead-letter queue.
"""

import json

from paali.aws import build_app

_app = None


def handler(event, context=None):
    global _app
    _app = _app or build_app()
    if "Records" not in event:                       # EventBridge Scheduler
        return _app.handle({"type": "check_forecast", "key": "schedule"})
    for record in event["Records"]:
        command = json.loads(record["body"])
        result = _app.handle(command)
        print(json.dumps({"command": command.get("type"), "key": command.get("key"), **result}))
