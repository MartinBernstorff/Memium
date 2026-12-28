import logging
import os
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated

import typer
from iterpy import Iter

from memium.destination.ankiconnect.anki_converter import AnkiPromptConverter
from memium.destination.ankiconnect.ankiconnect_requester import (
    ANKICONNECT_URL,
    AnkiConnectCommand,
    AnkiRequester,
)
from memium.destination.ankiconnect.deck_path import resolve_deck_path_in_anki
from memium.destination.ankiconnect.note_store import AnkiNoteStore
from memium.destination.ankiconnect.syncer import Syncer
from memium.raw_processors.categoriser import Categoriser
from memium.raw_processors.title_as_answer import TitleAsAnswerProcessor
from memium.source.document_source import MarkdownDocumentSource
from memium.source.extractors.extractor_qa import QAPromptExtractor
from memium.source.extractors.extractor_table import TableExtractor
from memium.source.prompt import QAWithDoc
from memium.source.prompt_source import DocumentPromptSource
from memium.sync_state import SyncInputs, SyncStateFile

log = logging.getLogger(__name__)

app = typer.Typer()

DEFAULT_FULL_SYNC_HOURS = 24.0


def _log_with_prefix(prefix: str, prompts: Sequence[QAWithDoc]) -> Sequence[QAWithDoc]:
    log.info(f"{prefix}: {len(prompts)}")
    return prompts


def _pkg_version() -> str | None:
    try:
        return version("memium")
    except PackageNotFoundError:
        return None


def _anki_requester() -> AnkiRequester:
    return AnkiRequester(
        ankiconnect_url=ANKICONNECT_URL,
        max_wait_seconds=300,
        api_key=os.getenv("ANKICONNECT_API_KEY"),
    )


def _sync_with_ankiweb(anki_requester: AnkiRequester) -> None:
    log.info("Syncing Anki with AnkiWeb")
    anki_requester.invoke(AnkiConnectCommand.SYNC)


def main(
    deck_name: str,
    input_dir: Path,
    vault_name: str | None = None,
    state_dir: Path | None = None,
    max_deletions: int | None = None,
    sync_ankiweb: bool = False,
    full_sync_hours: float = DEFAULT_FULL_SYNC_HOURS,
):
    """Sync the notes to Anki, unless nothing changed since the last successful sync."""
    state_dir = state_dir or input_dir / ".memium"
    document_source = MarkdownDocumentSource(directory=input_dir, vault_name=vault_name)
    state_file = SyncStateFile(state_dir / "last_sync.json")

    # Captured before reading the notes, so that the next sync picks up edits made during this one
    started_at = datetime.now(UTC)
    # max_deletions and sync_ankiweb are left out, since they do not affect which cards a successful sync results in
    pkg_version = _pkg_version()
    inputs = (
        SyncInputs(
            memium_version=pkg_version,
            deck_name=deck_name,
            vault_name=vault_name,
            input_dir=input_dir.absolute(),
            notes_fingerprint=document_source.fingerprint(),
        )
        if pkg_version is not None
        else None
    )

    if inputs is not None and state_file.is_up_to_date(
        inputs, now=started_at, max_age=timedelta(hours=full_sync_hours)
    ):
        log.info("Skipped updating the deck, since nothing changed since the last sync")
        if sync_ankiweb:
            _sync_with_ankiweb(_anki_requester())
        return

    # If this sync fails halfway, Anki no longer matches the last successful one
    state_file.clear()
    _sync_notes(
        deck_name=deck_name,
        document_source=document_source,
        state_dir=state_dir,
        max_deletions=max_deletions,
        sync_ankiweb=sync_ankiweb,
    )
    if inputs is not None:
        state_file.write(inputs, synced_at=started_at)


def _sync_notes(
    deck_name: str,
    document_source: MarkdownDocumentSource,
    state_dir: Path,
    max_deletions: int | None,
    sync_ankiweb: bool,
) -> None:
    # Get the inputs
    qa_extractor = QAPromptExtractor(question_prefix="Q.", answer_prefix="A.")
    source_prompts = DocumentPromptSource(
        document_ingester=document_source, prompt_extractors=[qa_extractor, TableExtractor()]
    ).get_prompts()

    # Apply transformations
    transformed_source_prompts = (
        Iter([source_prompts])
        .map(Categoriser(cache_dir=state_dir / ".cache", max_concurrency=400))
        .map(lambda x: _log_with_prefix("After categorisations: ", x))
        .map(
            TitleAsAnswerProcessor(
                question_matcher="Definition?", reversed_question="Term for '%s'?"
            )
        )
        .map(lambda x: _log_with_prefix("After definition: ", x))
        .map(
            TitleAsAnswerProcessor(
                question_matcher="Use when?", reversed_question="What should we use for '%s'?"
            )
        )
        .map(lambda x: _log_with_prefix("After use: ", x))
        .map(
            TitleAsAnswerProcessor(
                question_matcher="Avoid when?", reversed_question="What should we avoid when '%s'?"
            )
        )
        .map(lambda x: _log_with_prefix("After when: ", x))
        .map(
            TitleAsAnswerProcessor(
                question_matcher="Antonym?", reversed_question="What is the antonym of '%s'?"
            )
        )
        .map(lambda x: _log_with_prefix("After antonym: ", x))
        .flatten()
        .to_list()
    )

    # Determine diff
    anki_requester = _anki_requester()
    root_deck = resolve_deck_path_in_anki(deck_name, anki_requester)
    log.info(f"Syncing to deck '{root_deck}'")
    note_store = AnkiNoteStore(anki_requester=anki_requester, root_deck=root_deck)

    syncer = Syncer(
        source_prompts=transformed_source_prompts,
        destination_prompts=note_store.get_all_sans_decks(),
        converter=AnkiPromptConverter(root_deck=root_deck),
        note_store=note_store,
        max_deletions=max_deletions,
    )
    syncer.sync()

    if sync_ankiweb:
        _sync_with_ankiweb(anki_requester)


@app.command()
def cli(
    input_dir: Annotated[
        Path,
        typer.Option(
            help="Where to extract prompts from.",
            dir_okay=True,
            file_okay=False,
            exists=True,
            readable=True,
            writable=False,
        ),
    ],
    watch_seconds: Annotated[
        int | None, typer.Option(help="Keep running, updating Anki deck every [ARG] seconds")
    ] = None,
    deck_name: Annotated[
        str,
        typer.Option(
            help="Name of the Anki deck, e.g. 'Memium'. Matched against the end of existing deck paths, so the deck can be moved within Anki. If several decks match, add parent decks, e.g. 'Parent deck::Memium'."
        ),
    ] = "Memium",
    vault_name: Annotated[
        str | None,
        typer.Option(
            help="Name of the Obsidian vault, as it appears on the host, so that the Obsidian button on each card opens that vault. Omit to let Obsidian use whichever vault is active."
        ),
    ] = None,
    state_dir: Annotated[
        Path | None,
        typer.Option(
            help="Where to keep logs, the cache of categories and the state of the last sync. Defaults to .memium in the input directory.",
            file_okay=False,
        ),
    ] = None,
    log_file: Annotated[
        bool, typer.Option(help="Write a log file for each run, in addition to the output.")
    ] = True,
    max_deletions: Annotated[
        int | None,
        typer.Option(
            help="Fail without changing anything if more notes than this would be deleted from Anki. Protects review history if the input directory is incomplete.",
            min=0,
        ),
    ] = None,
    sync_ankiweb: Annotated[
        bool, typer.Option(help="Make Anki sync with AnkiWeb after updating the deck.")
    ] = False,
    full_sync_hours: Annotated[
        float,
        typer.Option(
            help="A sync is skipped if no notes or options changed since the last one. Sync anyway if that is this many hours ago, to correct changes made in Anki. 0 to never skip.",
            min=0,
        ),
    ] = DEFAULT_FULL_SYNC_HOURS,
    skip_sync: Annotated[
        bool, typer.Option(help="Skip all syncing, useful for smoketesting of the interface")
    ] = False,
):
    start_time = datetime.now()
    state_dir = state_dir or input_dir / ".memium"
    state_dir.mkdir(parents=True, exist_ok=True)

    date = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_path = state_dir / f"{date}-memium.log"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_path))

    logging.basicConfig(
        handlers=handlers,
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y/%m/%d %H:%M:%S",
    )

    if skip_sync:
        log.info("Skipping sync")
        return

    pkg_version = _pkg_version()
    if pkg_version is not None:
        log.info(f"Running memium version {pkg_version}")
    else:
        log.info("Running memium from local source")
    if log_file:
        log.info(f"Logging to {log_path}")

    # The watching logic requires having a "core" which can terminate.
    # Alternatively, we could do a recursive call, but that would result in
    # an infinitely growing stack.
    main_fn = partial(
        main,
        deck_name=deck_name,
        input_dir=input_dir,
        vault_name=vault_name,
        state_dir=state_dir,
        max_deletions=max_deletions,
        sync_ankiweb=sync_ankiweb,
        full_sync_hours=full_sync_hours,
    )
    main_fn()

    if log_file:
        log.info(f"Logged to {log_path}")

    if watch_seconds:
        log.info(
            f"Sync complete in {(datetime.now() - start_time).total_seconds()} seconds, sleeping for {watch_seconds} seconds"
        )
        time.sleep(watch_seconds)
        main_fn()


if __name__ == "__main__":
    app()
