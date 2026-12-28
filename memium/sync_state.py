"""Remembers the last successful sync, so that syncs where nothing changed can be skipped."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ValidationError

log = logging.getLogger(__name__)


class SyncInputs(BaseModel):
    """Everything outside Anki that decides the result of a sync."""

    # A new version may extract or render prompts differently
    memium_version: str
    deck_name: str
    vault_name: str | None
    input_dir: Path
    notes_fingerprint: str


class SyncState(BaseModel):
    inputs: SyncInputs
    synced_at: AwareDatetime


@dataclass(frozen=True)
class SyncStateFile:
    path: Path

    def _read(self) -> SyncState | None:
        try:
            return SyncState.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValidationError) as e:
            log.warning(f"Could not read {self.path}, ignoring it: {type(e).__name__}")
            return None

    def is_up_to_date(self, inputs: SyncInputs, now: datetime, max_age: timedelta) -> bool:
        state = self._read()
        if state is None or state.inputs != inputs:
            return False
        # A negative age means that the clock was changed, so the age is unknown
        return timedelta(0) <= now - state.synced_at < max_age

    def write(self, inputs: SyncInputs, synced_at: datetime) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(SyncState(inputs=inputs, synced_at=synced_at).model_dump_json())
        temporary.replace(self.path)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
