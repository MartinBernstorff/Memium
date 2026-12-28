import pytest

from memium.conftest import FakeAnki
from memium.destination.ankiconnect.ankiconnect_requester import AnkiConnectCommand, AnkiRequester


@pytest.mark.parametrize(("api_key", "expected"), [("secret", {"key": "secret"}), (None, {})])
def test_api_key_is_sent_only_if_set(
    fake_anki: FakeAnki, api_key: str | None, expected: dict[str, str]
):
    AnkiRequester(fake_anki.url, max_wait_seconds=0, api_key=api_key).invoke(
        AnkiConnectCommand.DECK_NAMES
    )

    assert fake_anki.requests == [{"action": "deckNames", "params": {}, "version": 6, **expected}]
