"""One DynamoDB table. Every item is (PK, SK, data as JSON, rev).

All writes go through `transact`, which gives us three things at once:
  * optimistic locking: a write can require the rev it read,
  * create-once: rev=0 means the item must not exist yet (idempotency keys),
  * atomicity: all of the writes happen or none do.
"""

import json
from dataclasses import dataclass

import boto3


@dataclass
class Item:
    pk: str
    sk: str
    data: dict
    rev: int


@dataclass
class Put:
    pk: str
    sk: str
    data: dict
    rev: int | None = None    # None = overwrite, 0 = must not exist, n = must still be n
    ttl: int | None = None


class Conflict(Exception):
    def __init__(self, failed):
        super().__init__(f"conditional writes failed at {failed}")
        self.failed = failed


class Store:
    def __init__(self, table, client=None):
        self.table = table
        self.client = client or boto3.client("dynamodb")

    @staticmethod
    def _item(raw):
        return Item(raw["PK"]["S"], raw["SK"]["S"], json.loads(raw["data"]["S"]), int(raw["rev"]["N"]))

    def get(self, pk, sk):
        raw = self.client.get_item(
            TableName=self.table, Key={"PK": {"S": pk}, "SK": {"S": sk}}, ConsistentRead=True
        ).get("Item")
        return self._item(raw) if raw else None

    def query(self, pk, prefix=""):
        args = {
            "TableName": self.table,
            "ConsistentRead": True,
            "KeyConditionExpression": "PK = :p",
            "ExpressionAttributeValues": {":p": {"S": pk}},
        }
        if prefix:
            args["KeyConditionExpression"] += " AND begins_with(SK, :s)"
            args["ExpressionAttributeValues"][":s"] = {"S": prefix}
        items = []
        while True:
            page = self.client.query(**args)
            items.extend(self._item(raw) for raw in page["Items"])
            if "LastEvaluatedKey" not in page:
                return items
            args["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def transact(self, puts):
        actions = []
        for p in puts:
            item = {
                "PK": {"S": p.pk}, "SK": {"S": p.sk},
                "data": {"S": json.dumps(p.data, sort_keys=True)},
                "rev": {"N": str((p.rev or 0) + 1)},
            }
            if p.ttl:
                item["ttl"] = {"N": str(p.ttl)}
            action = {"TableName": self.table, "Item": item}
            if p.rev == 0:
                action["ConditionExpression"] = "attribute_not_exists(PK)"
            elif p.rev is not None:
                action["ConditionExpression"] = "rev = :r"
                action["ExpressionAttributeValues"] = {":r": {"N": str(p.rev)}}
            actions.append({"Put": action})
        try:
            self.client.transact_write_items(TransactItems=actions)
        except self.client.exceptions.TransactionCanceledException as error:
            reasons = error.response.get("CancellationReasons", [])
            failed = [i for i, r in enumerate(reasons) if r.get("Code") not in (None, "None")]
            raise Conflict(failed) from error

    def delete_partition(self, pk):
        keys = [(item.pk, item.sk) for item in self.query(pk)]
        for i in range(0, len(keys), 25):
            batch = [{"DeleteRequest": {"Key": {"PK": {"S": p}, "SK": {"S": s}}}} for p, s in keys[i:i + 25]]
            pending = {self.table: batch}
            while pending:
                pending = self.client.batch_write_item(RequestItems=pending).get("UnprocessedItems") or None
