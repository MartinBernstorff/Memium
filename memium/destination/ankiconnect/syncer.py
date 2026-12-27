import difflib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from iterpy import Arr

from memium.destination.ankiconnect.anki_converter import AnkiPromptConverter
from memium.destination.ankiconnect.anki_model import AnkiNoteID, AnkiQAModel
from memium.source.prompt import QAWithDoc, SchedulingUIDStr

log = logging.getLogger(__name__)


class TooManyDeletionsError(Exception):
    pass


class NoteStore(Protocol):
    """The part of the destination the syncer needs. AnkiNoteStore implements it."""

    def create(self, note: Sequence[AnkiQAModel]) -> Sequence[AnkiNoteID]: ...

    def update(self, note: AnkiQAModel) -> None: ...

    def delete(self, note_ids: Sequence[AnkiNoteID]) -> None: ...


def _split_duplicates(
    notes: Sequence[AnkiQAModel],
) -> tuple[dict[SchedulingUIDStr, AnkiQAModel], Sequence[AnkiQAModel]]:
    """Pick one note per scheduling ID, and return the rest as duplicates.

    Duplicates occur when syncs overlap, since each creates the notes missing when it started.
    Keeps a reviewed note, to preserve scheduling, then the oldest. The choice is deterministic, so overlapping syncs delete the same duplicates."""
    kept: dict[SchedulingUIDStr, AnkiQAModel] = {}
    duplicates: list[AnkiQAModel] = []

    for note in sorted(notes, key=lambda it: (not it.reviewed, it.destination_id or 0)):
        uid = note.raw_prompt.scheduling_uid_str
        if uid in kept:
            duplicates.append(note)
        else:
            kept[uid] = note

    return kept, duplicates


@dataclass
class Syncer:
    source_prompts: Sequence[QAWithDoc]
    destination_prompts: Sequence[AnkiQAModel]
    converter: AnkiPromptConverter
    note_store: NoteStore
    # Protects the review history if notes are missing from the source, e.g. since it is half-downloaded.
    max_deletions: int | None = None

    def __post_init__(self) -> None:
        self.source_sched_id2source_prompt = {p.scheduling_str: p for p in self.source_prompts}
        self.destination_id2source_prompt, self.duplicates = _split_duplicates(
            self.destination_prompts
        )

    def sync(self) -> None:
        self._check_deletions()
        self._delete_duplicates()
        self._handle_on_both()
        self._handle_only_in_source()
        self._handle_only_in_destination()

    def _only_in_destination(self) -> set[SchedulingUIDStr]:
        return self.destination_id2source_prompt.keys() - self.source_sched_id2source_prompt.keys()

    def _check_deletions(self) -> None:
        deletions = len(self._only_in_destination())
        if self.max_deletions is not None and deletions > self.max_deletions:
            raise TooManyDeletionsError(
                f"Would delete {deletions} notes from Anki, but at most {self.max_deletions} are allowed. Nothing was changed. If this is intended, sync once with a higher --max-deletions."
            )

    def _delete_duplicates(self) -> None:
        note_ids = [it.destination_id for it in self.duplicates if it.destination_id is not None]
        log.info(f"Deleting {len(note_ids)} duplicate notes from Anki")
        self.note_store.delete(note_ids)

    def _update(self, scheduling_id: SchedulingUIDStr):
        source = self.source_sched_id2source_prompt[scheduling_id]
        destination = self.destination_id2source_prompt[scheduling_id]
        converted_source = self.converter.to_destination(source)

        candidate_update = AnkiQAModel(
            Question=converted_source.Question,
            Answer=converted_source.Answer,
            Extra=converted_source.Extra,
            raw_prompt=converted_source.raw_prompt,
            tags=converted_source.tags,
            root_deck=converted_source.root_deck,
            destination_id=destination.destination_id,
            card_ids=destination.card_ids,
        )

        candidate_identity = candidate_update.sync_identity()
        destination_identity = destination.sync_identity()
        needs_update = candidate_identity != destination_identity

        if needs_update:
            self.note_store.update(candidate_update)

    def _handle_on_both(self) -> set[SchedulingUIDStr]:
        common_ids = (
            self.source_sched_id2source_prompt.keys() & self.destination_id2source_prompt.keys()
        )

        Arr(common_ids).map(lambda id_: self._update(id_))

        return common_ids

    def _handle_only_in_source(self) -> Sequence[AnkiNoteID]:
        only_in_source_ids = (
            self.source_sched_id2source_prompt.keys() - self.destination_id2source_prompt.keys()
        )

        created_notes: list[AnkiNoteID] = []

        for source_id in only_in_source_ids:
            source_prompt = self.source_sched_id2source_prompt[source_id]
            converted_source_note = self.converter.to_destination(source_prompt)

            closest_matches_on_destination = difflib.get_close_matches(  # type: ignore # Keep this, helpful for debugging
                source_prompt.scheduling_str,
                self.destination_id2source_prompt.keys(),
                n=3,
                cutoff=0.0,
            )
            created_notes.append(self.note_store.create([converted_source_note])[0])

        return created_notes

    def _handle_only_in_destination(self) -> set[SchedulingUIDStr]:
        only_in_destination_ids = self._only_in_destination()
        notes = (
            Arr(only_in_destination_ids)
            .map(lambda id_: self.destination_id2source_prompt[id_])
            .map(lambda it: it.destination_id)
            .to_list()
        )

        note_ids = [it for it in notes if it is not None]

        log.info(f"Deleting {len(note_ids)} notes from Anki")
        self.note_store.delete(note_ids)

        return only_in_destination_ids
