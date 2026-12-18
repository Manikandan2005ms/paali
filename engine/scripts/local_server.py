"""The whole API on your laptop, with no AWS account. Data lives in memory.

    python engine/scripts/local_server.py          -> http://localhost:8000

Writes need the header  x-paali-key: local-dev-key  (local use only).
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.update({"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                   "CAPTAIN_KEY": "local-dev-key"})
os.environ.pop("COMMAND_QUEUE_URL", None)

from moto import mock_aws  # noqa: E402

from handlers import api  # noqa: E402
from paali.service import Paali  # noqa: E402
from paali.store import Store  # noqa: E402
from tests.test_flow import make_table  # noqa: E402

PORT = int(os.environ.get("PORT", "8000"))


class Handler(BaseHTTPRequestHandler):
    def _serve(self):
        length = int(self.headers.get("content-length") or 0)
        event = {
            "requestContext": {"http": {"method": self.command}},
            "rawPath": self.path.split("?")[0],
            "headers": dict(self.headers),
            "body": self.rfile.read(length).decode("utf-8") if length else None,
        }
        response = api.handler(event)
        body = response.get("body", "").encode("utf-8")
        self.send_response(response["statusCode"])
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("access-control-allow-origin", "*")
        self.send_header("access-control-allow-headers", "content-type,x-paali-key,idempotency-key")
        self.send_header("access-control-allow-methods", "GET,POST,OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_OPTIONS = _serve


def main():
    with mock_aws():
        api._app = Paali(Store(make_table()))
        api._app.handle({"type": "reset_demo", "key": "local-start", "groupId": "demo"})
        print(f"Paali local API on http://localhost:{PORT}", flush=True)
        print(json.dumps({"try": f"http://localhost:{PORT}/nights/demo/2023-01-13", "key": "local-dev-key"}), flush=True)
        HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
