import json
import logging
import os
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from time import monotonic, sleep
from typing import Any

from memium.environment import in_docker

log = logging.getLogger(__name__)


class AnkiConnectCommand(Enum):
    # Notes
    ADD_NOTE = "addNote"
    GET_NOTE_INFOS = "notesInfo"
    UPDATE_NOTE = "updateNote"
    UPDATE_NOTE_TAGS = "updateNoteTags"
    DELETE_NOTES = "deleteNotes"

    # Cards
    CARD_INFO = "cardsInfo"
    CARDS_TO_NOTES = "cardsToNotes"
    FIND_CARDS = "findCards"
    CHANGE_DECK = "changeDeck"

    # Decks
    CREATE_DECK = "createDeck"
    DECK_NAMES = "deckNames"
    DELETE_DECKS = "deleteDecks"

    # Collection
    SYNC = "sync"


def default_ankiconnect_url() -> str:
    """Use the address in ANKICONNECT_URL, or else Anki on this machine."""
    if url := os.getenv("ANKICONNECT_URL"):
        return url
    return "http://host.docker.internal:8765" if in_docker() else "http://127.0.0.1:8765"


ANKICONNECT_URL = default_ankiconnect_url()

# AnkiConnect rejects requests with these while another client syncs or changes the collection.
# It checks before running the action, so sending the request again cannot apply it twice.
BUSY_ERRORS = frozenset(
    {
        "Collection lifecycle operation is active.",
        "A collection operation is active.",
        "Anki has an active collection operation.",
    }
)


def anki_connect_is_live(ankiconnect_url: str = ANKICONNECT_URL) -> bool:
    try:
        if urllib.request.urlopen(ankiconnect_url).getcode() == 200:
            return True
        raise Exception
    except Exception as err:
        log.info(f"Attempted connection on {ankiconnect_url}")
        log.info(
            "Unable to reach anki connect. Make sure anki is running and the Anki Connect addon is installed."
        )
        log.error(f"Error was {err}")

    return False


@dataclass
class AnkiRequester:
    ankiconnect_url: str
    max_wait_seconds: int
    # Only needed if AnkiConnect is configured with an apiKey.
    api_key: str | None = field(default=None, repr=False)
    max_busy_seconds: float = 120
    busy_poll_seconds: float = 3

    def __post_init__(self) -> None:
        seconds_waited = 0
        while not anki_connect_is_live(ankiconnect_url=self.ankiconnect_url):
            if seconds_waited >= self.max_wait_seconds:
                raise ConnectionError(f"Could not connect to AnkiConnect at {self.ankiconnect_url}")

            poll_seconds = 10
            log.info(f"AnkiConnect is not live, waiting {poll_seconds} seconds...")
            seconds_waited += poll_seconds
            sleep(poll_seconds)

    def _request(self, action: Any, **params: Any) -> dict[str, Any]:
        request = {"action": action, "params": params, "version": 6}
        return request if self.api_key is None else {**request, "key": self.api_key}

    def invoke(self, action: AnkiConnectCommand, **params: Any) -> Any:
        """Helper for invoking actions with anki-connect. Waits if Anki is busy.
        Args:
            action (string): the action to invoke
        Raises:
            Exception: invalid fields provided
        Returns:
            Any: the response from anki connect
        """
        requestJson = json.dumps(self._request(action.value, **params)).encode("utf-8")
        deadline = monotonic() + self.max_busy_seconds
        while True:
            response = json.load(
                urllib.request.urlopen(urllib.request.Request(self.ankiconnect_url, requestJson))
            )
            if len(response) != 2:
                raise Exception("response has an unexpected number of fields")
            error = response["error"]
            if error is None:
                return response["result"]
            if error not in BUSY_ERRORS or monotonic() >= deadline:
                raise Exception(error)

            log.info(f"Anki is busy, retrying {action.value} in {self.busy_poll_seconds} seconds")
            sleep(self.busy_poll_seconds)
