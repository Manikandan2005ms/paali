"""DynamoDB Streams -> send the stored message.

If SENDER_FUNCTION is set (the Telegram sender), each message is passed to it.
Otherwise it is only logged, so the engine works before the bot exists.
"""

import json
import os

import boto3


def handler(event, context=None):
    sender = os.environ.get("SENDER_FUNCTION")
    client = boto3.client("lambda") if sender else None
    for record in event.get("Records", []):
        if record.get("eventName") != "INSERT":
            continue
        message = json.loads(record["dynamodb"]["NewImage"]["data"]["S"])
        if sender:
            client.invoke(FunctionName=sender, InvocationType="Event", Payload=json.dumps(message).encode())
        else:
            print(json.dumps({"outbox": message}, ensure_ascii=False))
