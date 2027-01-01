import pytest

from memium.conftest import FakeAnki
from memium.destination.ankiconnect.ankiconnect_requester import (
    BUSY_ERRORS,
    AnkiConnectCommand,
    AnkiRequester,
)


@pytest.mark.parametrize(("api_key", "expected"), [("secret", {"key": "secret"}), (None, {})])
def test_api_key_is_sent_only_if_set(
    fake_anki: FakeAnki, api_key: str | None, expected: dict[str, str]
):
    AnkiRequester(fake_anki.url, max_wait_seconds=0, api_key=api_key).invoke(
        AnkiConnectCommand.DECK_NAMES
    )

    assert fake_anki.requests == [{"action": "deckNames", "params": {}, "version": 6, **expected}]


def _requester(fake_anki: FakeAnki, max_busy_seconds: float) -> AnkiRequester:
    return AnkiRequester(
        fake_anki.url, max_wait_seconds=0, max_busy_seconds=max_busy_seconds, busy_poll_seconds=0.01
    )


def test_retries_while_anki_is_busy(fake_anki: FakeAnki):
    fake_anki.errors = sorted(BUSY_ERRORS)

    _requester(fake_anki, max_busy_seconds=10).invoke(AnkiConnectCommand.SYNC)

    assert fake_anki.actions == ["sync"] * (len(BUSY_ERRORS) + 1)


def test_gives_up_if_anki_stays_busy(fake_anki: FakeAnki):
    error = "Collection lifecycle operation is active."
    fake_anki.errors = [error] * 1000

    with pytest.raises(Exception, match=error):
        _requester(fake_anki, max_busy_seconds=0.05).invoke(AnkiConnectCommand.SYNC)

    assert len(fake_anki.requests) > 1


def test_does_not_retry_other_errors(fake_anki: FakeAnki):
    fake_anki.errors = ["Sync authentication is not configured."]

    with pytest.raises(Exception, match="authentication"):
        _requester(fake_anki, max_busy_seconds=10).invoke(AnkiConnectCommand.SYNC)

    assert fake_anki.actions == ["sync"]
