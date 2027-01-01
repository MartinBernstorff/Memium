import pytest

from memium.destination.ankiconnect import ankiconnect_requester
from memium.destination.ankiconnect.ankiconnect_requester import default_ankiconnect_url


def test_uses_the_address_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANKICONNECT_URL", "http://anki.anki:8765")
    assert default_ankiconnect_url() == "http://anki.anki:8765"


@pytest.mark.parametrize(
    ("docker", "expected"),
    [(True, "http://host.docker.internal:8765"), (False, "http://127.0.0.1:8765")],
)
def test_defaults_to_anki_on_this_machine(
    monkeypatch: pytest.MonkeyPatch, docker: bool, expected: str
) -> None:
    monkeypatch.setenv("ANKICONNECT_URL", "")  # empty counts as not set
    monkeypatch.setattr(ankiconnect_requester, "in_docker", lambda: docker)
    assert default_ankiconnect_url() == expected
