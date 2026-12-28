import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from .document_source import MarkdownDocumentSource


class TestMarkdownIngester:
    def test_happy_path(self, tmp_path: Path):
        with (tmp_path / "test.md").open("w") as f:
            f.write(
                """# Hello World\n
    #anki/tag/test_tag #anki/tag/test_tag2 <!-- #comment_tag -->
    """
            )

        documents = MarkdownDocumentSource(directory=tmp_path).get_documents()

        assert len(documents) == 1
        document = documents[0]
        assert document.title == "test"
        assert document.tags == ["anki/tag/test_tag", "anki/tag/test_tag2", "comment_tag"]

    def test_documents_belong_to_the_given_vault(self, tmp_path: Path):
        (tmp_path / "test.md").write_text("# Hello World")

        documents = MarkdownDocumentSource(
            directory=tmp_path, vault_name="My Vault"
        ).get_documents()

        assert documents[0].vault_name == "My Vault"

    def test_display_title_includes_parent_path_from_root_dir(self, tmp_path: Path):
        vault = tmp_path / "vault"
        (vault / "projects" / "memium").mkdir(parents=True)
        (vault / "projects" / "memium" / "note.md").write_text("# Hello World")
        (vault / "top.md").write_text("# Hello World")

        documents = MarkdownDocumentSource(directory=vault).get_documents()

        assert sorted(doc.display_title for doc in documents) == [
            "note (vault/projects/memium)",
            "top (vault)",
        ]

    def test_ignores_trashed_notes(self, tmp_path: Path):
        # The vault itself lies under a `.trash` folder, which should not exclude it
        vault = tmp_path / ".trash" / "vault"
        (vault / ".trash" / "folder").mkdir(parents=True)
        (vault / ".trash" / "trashed.md").write_text("# Trashed")
        (vault / ".trash" / "folder" / "nested.md").write_text("# Trashed in a folder")
        (vault / "kept.md").write_text("# Kept")

        documents = MarkdownDocumentSource(directory=vault).get_documents()

        assert [doc.title for doc in documents] == ["kept"]

    def test_should_log_error_if_file_not_retrieved(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ):
        caplog.set_level(logging.WARNING)

        (tmp_path / "succesful.md").write_text("""# I should succeed""")

        failed_path = tmp_path / "failed.md"
        failed_path.write_text("""# I should fail""")
        # Change permission to write only
        # Removing read and execute permissions for owner, group and others
        failed_path.chmod(0o200)

        MarkdownDocumentSource(directory=tmp_path)._get_document_from_file(  # type: ignore[PrivateMethodUsage]
            Path("I do not exist")
        )
        assert "I do not exist" in caplog.records[0].message

    def test_sanitize_to_valid_markdown(self):
        input_str = (
            """Linking to a valid [[Note|Note Alias]], and can handle [[Note2|Multiple Aliases]]"""
        )
        expected_output = """Linking to a valid _Note Alias_, and can handle _Multiple Aliases_"""
        assert (
            MarkdownDocumentSource(directory=Path())._wikilinks_to_markdown(  # type: ignore[PrivateMethodUsage]
                input_str
            )
            == expected_output
        )


@dataclass(frozen=True)
class Ex:
    given: str
    # Required setup

    then: str
    # What the expected result is
    #
    type: str


@pytest.mark.parametrize(
    ("example"),
    [
        Ex("[[N|Alias]]", "_Alias_", "Base"),
        Ex(" [[N|Alias]] ", " _Alias_ ", "Spaces"),
        Ex("[[N/N2|Alias]]", "_Alias_", "Nesting"),
        Ex("[[-|A]]", "_A_", "Dash"),
        Ex("[[swe/Test]]", "_Test_", "Subdir"),
    ],
    ids=lambda x: x.type,
)
def test_sanitise_to_markdown(example: Ex):
    given = MarkdownDocumentSource._wikilinks_to_markdown(example.given)  # type: ignore
    then = example.then
    assert given == then


def _edit_keeping_size_and_mtime(vault: Path) -> None:
    note = vault / "folder" / "note.md"
    before = note.stat()
    time.sleep(0.02)  # Exceed the resolution of file timestamps
    note.write_text("B")
    os.utime(note, ns=(before.st_atime_ns, before.st_mtime_ns))


NOTE_CHANGES: dict[str, Callable[[Path], object]] = {
    "edit": lambda vault: (vault / "folder" / "note.md").write_text("Longer"),
    "edit keeping size and mtime": _edit_keeping_size_and_mtime,
    "add": lambda vault: (vault / "new.md").write_text("A"),
    "delete": lambda vault: (vault / "folder" / "note.md").unlink(),
    "rename": lambda vault: (vault / "folder" / "note.md").rename(vault / "folder" / "new.md"),
    "rename folder": lambda vault: (vault / "folder").rename(vault / "new"),
    "trash": lambda vault: (vault / "folder" / "note.md").rename(vault / ".trash" / "note.md"),
}

IRRELEVANT_CHANGES: dict[str, Callable[[Path], object]] = {
    "nothing": lambda _: None,
    "read": lambda vault: (vault / "folder" / "note.md").read_text(),
    "other file": lambda vault: (vault / "image.png").write_text("A"),
    "trashed note": lambda vault: (vault / ".trash" / "old.md").write_text("Longer"),
}


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    for path in ["folder/note.md", ".trash/old.md"]:
        (tmp_path / path).parent.mkdir()
        (tmp_path / path).write_text("A")
    # A note which cannot be read should not break the fingerprint
    (tmp_path / "broken link.md").symlink_to(tmp_path / "missing.md")
    return tmp_path


@pytest.mark.parametrize(
    ("change", "expect_changed"),
    [
        *(pytest.param(it, True, id=name) for name, it in NOTE_CHANGES.items()),
        *(pytest.param(it, False, id=name) for name, it in IRRELEVANT_CHANGES.items()),
    ],
)
def test_fingerprint(vault: Path, change: Callable[[Path], object], expect_changed: bool):
    source = MarkdownDocumentSource(directory=vault)
    before = source.fingerprint()

    change(vault)

    assert (source.fingerprint() != before) == expect_changed
