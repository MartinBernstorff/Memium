import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from memium.destination.ankiconnect.ankiconnect_requester import AnkiConnectCommand, AnkiRequester


@pytest.fixture
def anki() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """A server that records the requests it gets."""
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"result": [], "error": null}')

        def do_GET(self) -> None:
            self._answer()

        def do_POST(self) -> None:
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._answer()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", requests
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(("api_key", "expected"), [("secret", {"key": "secret"}), (None, {})])
def test_api_key_is_sent_only_if_set(
    anki: tuple[str, list[dict[str, Any]]], api_key: str | None, expected: dict[str, str]
):
    url, requests = anki

    AnkiRequester(url, max_wait_seconds=0, api_key=api_key).invoke(AnkiConnectCommand.DECK_NAMES)

    assert requests == [{"action": "deckNames", "params": {}, "version": 6, **expected}]
