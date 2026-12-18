"""AWS wiring shared by the Lambda handlers, configured by environment variables."""

import json
import os
import uuid

import boto3

from .service import Paali
from .store import Store


class Calls:
    """One Step Functions execution per wake-up call."""

    def __init__(self, state_machine_arn):
        self.arn = state_machine_arn
        self.client = boto3.client("stepfunctions")

    def start(self, turn):
        name = f"{turn['groupId']}-{turn['date']}-{turn['fieldId']}-{uuid.uuid4().hex[:8]}"[-80:]
        return self.client.start_execution(
            stateMachineArn=self.arn, name=name, input=json.dumps(turn))["executionArn"]

    def stop(self, execution_arn):
        try:
            self.client.stop_execution(executionArn=execution_arn, cause="plan changed")
        except self.client.exceptions.ExecutionDoesNotExist:
            pass

    def reply(self, token, answer):
        try:
            self.client.send_task_success(taskToken=token, output=json.dumps({"reply": answer}))
        except (self.client.exceptions.TaskTimedOut, self.client.exceptions.InvalidToken,
                self.client.exceptions.TaskDoesNotExist):
            pass    # the wait was already over


def build_app():
    arn = os.environ.get("STATE_MACHINE_ARN")
    return Paali(
        Store(os.environ["TABLE_NAME"]),
        calls=Calls(arn) if arn else None,
        reply_timeout=int(os.environ.get("REPLY_TIMEOUT_SECONDS", "300")),
    )


def enqueue(command):
    """One FIFO lane per pump (group), so events for a pump are handled in order."""
    boto3.client("sqs").send_message(
        QueueUrl=os.environ["COMMAND_QUEUE_URL"],
        MessageBody=json.dumps(command),
        MessageGroupId=command.get("groupId") or "demo",
        MessageDeduplicationId=command["key"][:128],
    )
