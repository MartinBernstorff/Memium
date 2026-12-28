import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from iterpy import Arr
from tqdm import tqdm

from .document import Document

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FileNotRetrievedError(Exception):
    path: Path
    error: Exception

    def __repr__(self) -> str:
        return f"{self.path}: Could not retrieve due to '{self.error}'"


class BaseDocumentSource(Protocol):
    def get_documents(self) -> Sequence[Document]: ...


class MarkdownDocumentSource(BaseDocumentSource):
    """Gets markdown documents. Returns valid markdown."""

    def __init__(self, directory: Path, vault_name: str | None = None) -> None:
        self.directory = directory
        self.vault_name = vault_name

    @staticmethod
    def _replace_wikilinks_with_styling(input_str: str) -> str:
        return input_str.replace("[[", "_").replace("]]", "_")

    @staticmethod
    def _remove_subfolder_from_wiki_links(text: str) -> str:
        ob = r"\[\["
        cb = r"\]\]"
        contents = r"\w|\s|\d|\-|\/"  # Word contents
        matches = re.findall(pattern=rf"{ob}[{contents}]+{cb}", string=text, flags=re.DOTALL)
        for m in matches:
            name = m.replace("[[", "").replace("]]", "").split("/")[-1]
            replacement_str = f"[[{name}]]"
            text = text.replace(m, replacement_str)

        return text

    @staticmethod
    def _only_alias_from_wiki_links(text: str) -> str:
        ob = r"\[\["  # Open bracket
        cb = r"\]\]"  # Close bracket
        word_contents = r"\w|\s|\d|\-"  # Word contents

        regex_pattern = rf"{ob}[{word_contents}|\/\(|\)]+\|[{word_contents}|\/]+{cb}"
        pattern_matches = re.findall(pattern=regex_pattern, string=text, flags=re.DOTALL)

        for match in pattern_matches:
            link_name = (
                re.findall(pattern=r"\|[\w|\s|\d|-]+\]\]", string=match)[0]
                .replace("|", "")
                .replace("]", "")
                .strip()
            )
            replacement_str = f"[[{link_name}]]"
            text = text.replace(match, replacement_str)

        return text

    @staticmethod
    def _wikilinks_to_markdown(input_str: str) -> str:
        return (
            Arr([input_str])
            .map(MarkdownDocumentSource._only_alias_from_wiki_links)
            .map(MarkdownDocumentSource._remove_subfolder_from_wiki_links)
            .map(MarkdownDocumentSource._replace_wikilinks_with_styling)
        )[0]

    def _get_document_from_file(self, file_path: Path) -> Document | FileNotRetrievedError:
        try:
            try:
                contents = file_path.read_text(encoding="utf8")
            except Exception as e:
                raise Exception(f"Could not read file {file_path}") from e

            try:
                sanitized = self._wikilinks_to_markdown(contents)
            except Exception as e:
                raise Exception(f"Could not sanitize file {file_path}") from e

            return Document(
                content=sanitized,
                source_path=file_path,
                vault_name=self.vault_name,
                root_dir=self.directory,
            )
        except Exception as e:
            log.warning(f"Could not retrieve {file_path}: {e}")
            return FileNotRetrievedError(file_path, e)

    def _note_paths(self) -> Sequence[Path]:
        # Obsidian moves deleted notes to `.trash` in the vault root. Compare relative paths,
        # so an input directory that itself lies under a `.trash` folder still works.
        return [
            path
            for path in self.directory.rglob("*.md")
            if path.relative_to(self.directory).parts[0] != ".trash"
        ]

    def fingerprint(self) -> str:
        """Changes if a note is edited, added, deleted or renamed. Does not read the notes."""
        return hashlib.sha256(
            "\n".join(sorted(map(self._file_fingerprint, self._note_paths()))).encode()
        ).hexdigest()

    def _file_fingerprint(self, path: Path) -> str:
        relative_path = str(path.relative_to(self.directory))
        try:
            stat = path.stat()
        except OSError as e:
            # E.g. a broken link, or a note deleted since it was listed
            return repr((relative_path, type(e).__name__))
        # File syncing can set the modification time, but not the change time (ctime)
        return repr((relative_path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))

    def get_documents(self) -> Sequence[Document]:
        md_files = self._note_paths()

        notes: list[Document | FileNotRetrievedError] = []

        with tqdm(total=len(md_files)) as pbar:
            for filepath in md_files:
                notes.append(self._get_document_from_file(filepath))
                pbar.update(1)

        return [note for note in notes if not isinstance(note, FileNotRetrievedError)]
