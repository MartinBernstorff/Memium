import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest


@dataclass
class FakeAnki:
    """An AnkiConnect server with an empty collection, which records the requests it gets."""

    url: str = ""
    requests: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    failing_action: str | None = None
    # Returned in order, one per request, before the server starts to answer normally
    errors: list[str] = field(default_factory=list[str])

    @property
    def actions(self) -> list[str]:
        return [it["action"] for it in self.requests]

    def respond(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(request)
        if self.errors:
            return {"result": None, "error": self.errors.pop(0)}
        if request["action"] == self.failing_action:
            return {"result": None, "error": "Failed"}
        return {"result": 1 if request["action"] == "addNote" else [], "error": None}


@pytest.fixture
def fake_anki() -> Iterator[FakeAnki]:
    anki = FakeAnki()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, body: dict[str, Any]) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self) -> None:
            self._answer({})

        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self._answer(anki.respond(request))

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    anki.url = f"http://127.0.0.1:{server.server_port}"
    yield anki
    server.shutdown()
    server.server_close()
