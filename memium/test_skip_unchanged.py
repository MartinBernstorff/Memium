"""Syncs are skipped when nothing changed. Runs the CLI against a fake AnkiConnect."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

import memium.__main__ as memium_main
from memium.conftest import FakeAnki
from memium.raw_processors import categoriser
from memium.raw_processors.categoriser import CachedCategory, CategoryValue
from memium.source.prompt import QAWithDoc

SKIP_MESSAGE = "Skipped updating the deck"


@dataclass
class Setup:
    anki: FakeAnki
    notes: Path
    state_dir: Path
    monkeypatch: pytest.MonkeyPatch

    @property
    def state_file(self) -> Path:
        return self.state_dir / "last_sync.json"

    def run(self, *args: str, expect_failure: bool = False) -> list[str]:
        """Run memium, and return the actions it requested from Anki."""
        self.anki.requests.clear()
        options = {
            "--input-dir": str(self.notes),
            "--state-dir": str(self.state_dir),
            "--deck-name": "Deck",
            "--vault-name": "Vault",
        }
        options.update(zip(args[::2], args[1::2], strict=True))
        flat = [part for option in options.items() for part in option]
        result = CliRunner().invoke(memium_main.app, [*flat, "--no-log-file", "--sync-ankiweb"])
        assert (result.exit_code != 0) == expect_failure, result.output
        return self.anki.actions

    def on_categorise(self, effect: Callable[[], object]) -> None:
        async def categorise(prompt: QAWithDoc) -> CachedCategory:  # noqa: ARG001
            effect()
            return CachedCategory(value=CategoryValue.OTHER)

        self.monkeypatch.setattr(categoriser, "_categorise", categorise)


@pytest.fixture
def setup(tmp_path: Path, fake_anki: FakeAnki, monkeypatch: pytest.MonkeyPatch) -> Setup:
    monkeypatch.setattr(memium_main, "ANKICONNECT_URL", fake_anki.url)
    monkeypatch.setattr(memium_main, "version", lambda _: "1.0.0")  # type: ignore[reportUnknownLambdaType]

    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "note.md").write_text("Q. Question?\nA. Answer")

    setup = Setup(fake_anki, notes, tmp_path / "state", monkeypatch)
    setup.on_categorise(lambda: None)
    return setup


def _is_full(actions: list[str]) -> bool:
    return "findCards" in actions


def test_unchanged_notes_are_skipped_but_still_synced_with_ankiweb(
    setup: Setup, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)

    first = setup.run()
    assert "addNote" in first
    assert first[-1] == "sync"
    assert SKIP_MESSAGE not in caplog.text

    assert setup.run() == ["sync"]
    assert SKIP_MESSAGE in caplog.text


def test_changed_notes_are_synced_once(setup: Setup):
    setup.run()

    (setup.notes / "note.md").write_text("Q. Question?\nA. Edited")

    assert _is_full(setup.run())
    assert not _is_full(setup.run())


@pytest.mark.parametrize("option", ["--deck-name", "--vault-name"])
def test_changed_option_causes_a_full_sync(setup: Setup, option: str):
    setup.run()

    assert _is_full(setup.run(option, "Other"))


def test_changed_input_dir_causes_a_full_sync(setup: Setup, tmp_path: Path):
    """Card titles contain the name of the input directory, even if it is a link to the same notes."""
    setup.run()
    link = tmp_path / "link"
    link.symlink_to(setup.notes)

    assert _is_full(setup.run("--input-dir", str(link)))
    assert not _is_full(setup.run("--input-dir", str(link)))


def test_changed_version_causes_a_full_sync(setup: Setup):
    setup.run()
    setup.monkeypatch.setattr(memium_main, "version", lambda _: "1.0.1")  # type: ignore[reportUnknownLambdaType]

    assert _is_full(setup.run())


@pytest.mark.parametrize("content", ["", "not json", "{}", '{"inputs": null, "synced_at": 1}'])
def test_unusable_state_causes_a_full_sync(setup: Setup, content: str):
    setup.run()
    setup.state_file.write_text(content)

    assert _is_full(setup.run())
    assert not _is_full(setup.run())


@pytest.mark.parametrize(("hours_ago", "expect_full"), [(23, False), (25, True), (-1, True)])
def test_full_sync_every_24_hours(setup: Setup, hours_ago: int, expect_full: bool):
    setup.run()
    state = json.loads(setup.state_file.read_text())
    state["synced_at"] = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
    setup.state_file.write_text(json.dumps(state))

    assert _is_full(setup.run()) == expect_full


def test_skipping_can_be_disabled(setup: Setup):
    setup.run()

    assert _is_full(setup.run("--full-sync-hours", "0"))


@pytest.mark.parametrize("failing_action", ["findCards", "addNote", "sync"])
def test_failed_sync_is_retried(setup: Setup, failing_action: str):
    setup.anki.failing_action = failing_action
    setup.run(expect_failure=True)
    setup.anki.failing_action = None

    assert _is_full(setup.run())


def test_failed_sync_invalidates_the_previous_state(setup: Setup):
    """It may have changed some of the cards before failing."""
    setup.run()
    setup.anki.failing_action = "addNote"
    setup.run("--deck-name", "Other", expect_failure=True)
    setup.anki.failing_action = None

    assert _is_full(setup.run())


def test_edit_during_a_sync_is_picked_up_by_the_next(setup: Setup):
    setup.on_categorise(lambda: (setup.notes / "note.md").write_text("Q. Question?\nA. Edited"))
    setup.run()
    setup.on_categorise(lambda: None)

    assert _is_full(setup.run())
    assert not _is_full(setup.run())


def test_state_does_not_reveal_notes(setup: Setup):
    (setup.notes / "Private title.md").write_text("Private content")
    setup.run()

    assert "Private" not in setup.state_file.read_text()
