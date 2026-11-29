"""The zip guard: what is skipped, stripped, refused, and what counts as a split."""

from __future__ import annotations

import io
import zipfile

import pytest

from freeflow.domain.archive import (
    Archive,
    ArchiveError,
    ArchiveTooLargeError,
    Entry,
    Limits,
    split_of,
)
from tests.fixtures.datasets import zip_bytes

LIMITS = Limits(max_entries=100, max_unpacked_bytes=10**6)


def open_zip(files: dict[str, bytes], limits: Limits = LIMITS) -> Archive:
    return Archive(io.BytesIO(zip_bytes(files)), limits)


def paths(archive: Archive) -> list[str]:
    return [e.path for e in archive.files]


def test_entry_properties() -> None:
    e = Entry("a/b/Cat.JPG", 3)
    assert (e.parts, e.name, e.ext, e.is_image) == (
        ["a", "b", "Cat.JPG"],
        "Cat.JPG",
        ".jpg",
        True,
    )
    assert Entry("notes", 1).ext == "" and not Entry("notes", 1).is_image
    assert Entry(".hidden", 1).ext == ""
    assert not Entry("a.txt", 1).is_image


def test_not_a_zip() -> None:
    with pytest.raises(ArchiveError, match="not a valid zip"):
        Archive(io.BytesIO(b"hello"), LIMITS)


def test_junk_entries_are_skipped() -> None:
    a = open_zip(
        {
            "__MACOSX/x/._a.png": b"1",
            "x/.DS_Store": b"1",
            "x/a.png": b"1",
            "x/b.png": b"2",
        }
    )
    assert paths(a) == ["a.png", "b.png"]


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["wrap/images/a.png", "wrap/labels/a.txt"], ["images/a.png", "labels/a.txt"]),
        (["images/a.png", "labels/a.txt"], ["images/a.png", "labels/a.txt"]),
        (["train/a.png", "train/a.txt"], ["train/a.png", "train/a.txt"]),
        (["wrap/a.png", "other/b.png"], ["wrap/a.png", "other/b.png"]),  # two roots
        (["top.png", "wrap/a.png"], ["top.png", "wrap/a.png"]),  # a file at the root
    ],
)
def test_only_a_single_non_layout_wrapper_folder_is_stripped(
    names: list[str], expected: list[str]
) -> None:
    assert paths(open_zip(dict.fromkeys(names, b"x"))) == expected


def test_backslashes_and_dot_segments_are_normalised() -> None:
    files = {"./d\\a\\b.png": b"x", "d/c.png": b"x"}
    assert paths(open_zip(files)) == ["a/b.png", "c.png"]  # "d" is the wrapper


@pytest.mark.parametrize("name", ["../evil.png", "a/../../evil.png", "/abs/a.png"])
def test_unsafe_paths_are_refused(name: str) -> None:
    with pytest.raises(ArchiveError, match="unsafe path"):
        open_zip({name: b"x"})


def test_duplicate_entries_are_refused() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.png", b"1")
        with pytest.warns(UserWarning, match="Duplicate name"):
            z.writestr("a.png", b"2")
    with pytest.raises(ArchiveError, match="duplicate entry"):
        Archive(io.BytesIO(buf.getvalue()), LIMITS)


def test_encrypted_entries_are_refused() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.png", b"1")
    raw = bytearray(buf.getvalue())
    # general purpose flag bit 0 sits at offset 6 (local) / 8 (central directory)
    for sig, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        raw[raw.index(sig) + offset] |= 1
    with pytest.raises(ArchiveError, match="encrypted"):
        Archive(io.BytesIO(bytes(raw)), LIMITS)


def test_limits() -> None:
    files = {f"{i}.png": b"x" * 10 for i in range(5)}
    with pytest.raises(ArchiveTooLargeError, match="more than 4 files"):
        open_zip(files, Limits(4, 10**6))
    with pytest.raises(ArchiveTooLargeError, match="unpacks to more than 49"):
        open_zip(files, Limits(10, 49))
    open_zip(files, Limits(5, 50))  # exactly at the limits is fine


def test_read_returns_bytes_and_enforces_a_cap() -> None:
    a = open_zip({"a.txt": b"hello"})
    assert a.read("a.txt") == b"hello"
    assert a.read("a.txt", 5) == b"hello"
    with pytest.raises(ArchiveTooLargeError, match="larger than 4 bytes"):
        a.read("a.txt", 4)
    a.close()


def test_corrupt_entry_is_an_archive_error_on_read() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", b"hello hello hello hello")
    raw = bytearray(buf.getvalue())
    start = raw.index(b"a.txt") + len("a.txt")
    raw[start : start + 4] = b"\xff\xff\xff\xff"  # damage the deflate stream
    a = Archive(io.BytesIO(bytes(raw)), LIMITS)
    with pytest.raises(ArchiveError, match="corrupt"):
        a.read("a.txt")


@pytest.mark.parametrize(
    ("parts", "split"),
    [
        (["images", "train", "a.png"], "train"),
        (["Valid", "images", "a.png"], "val"),
        (["testing", "a.png"], "test"),
        (["train"], None),  # the last part is the file, never a split
        (["images", "a.png"], None),
        (["x", "train", "val", "a.png"], "train"),  # outermost wins
    ],
)
def test_split_of(parts: list[str], split: str | None) -> None:
    assert split_of(parts) == split
