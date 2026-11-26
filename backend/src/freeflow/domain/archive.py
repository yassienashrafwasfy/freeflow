"""Safe, read-only view of an uploaded dataset zip.

Nothing is extracted to disk: paths are only dictionary keys, entries are read on
demand, and every size is checked against ``Limits`` before anything is read.
"""

from __future__ import annotations

import zipfile
import zlib
from dataclasses import dataclass
from typing import IO

IMAGE_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
)
# Folders that mean train/val/test (Roboflow calls validation ``valid``).
SPLITS = {
    "train": "train",
    "training": "train",
    "val": "val",
    "valid": "val",
    "validation": "val",
    "test": "test",
    "testing": "test",
}
# A single top-level folder with one of these names is layout, not a wrapper.
_LAYOUT_DIRS = frozenset(
    {"images", "labels", "jpegimages", "annotations", "imagesets", *SPLITS}
)


class ArchiveError(Exception):
    """The upload is not a usable zip (maps to HTTP 400)."""


class ArchiveTooLargeError(Exception):
    """A configured size/entry limit was exceeded (maps to HTTP 413)."""


@dataclass(frozen=True, slots=True)
class Limits:
    max_entries: int
    max_unpacked_bytes: int


@dataclass(frozen=True, slots=True)
class Entry:
    path: str  # normalised, wrapper stripped, "/"-separated
    size: int

    @property
    def parts(self) -> list[str]:
        return self.path.split("/")

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def ext(self) -> str:
        dot = self.name.rfind(".")
        return self.name[dot:].lower() if dot > 0 else ""

    @property
    def is_image(self) -> bool:
        return self.ext in IMAGE_EXTENSIONS


def _junk(parts: list[str]) -> bool:
    return "__MACOSX" in parts or parts[-1].startswith(".")


class Archive:
    def __init__(self, fileobj: IO[bytes], limits: Limits) -> None:
        try:
            self._zip = zipfile.ZipFile(fileobj)
        except (zipfile.BadZipFile, ValueError, OSError):
            raise ArchiveError("the upload is not a valid zip archive") from None
        infos = [i for i in self._zip.infolist() if not i.is_dir()]
        if len(infos) > limits.max_entries:
            raise ArchiveTooLargeError(
                f"archive has more than {limits.max_entries} files"
            )
        if sum(i.file_size for i in infos) > limits.max_unpacked_bytes:
            raise ArchiveTooLargeError(
                f"archive unpacks to more than {limits.max_unpacked_bytes} bytes"
            )
        named: list[tuple[list[str], zipfile.ZipInfo]] = []
        for info in infos:
            if info.flag_bits & 0x1:
                raise ArchiveError(f"{info.filename} is encrypted")
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
            parts = [p for p in parts if p != "."]
            if not parts or ".." in parts or info.filename.startswith(("/", "\\")):
                raise ArchiveError(f"unsafe path in archive: {info.filename!r}")
            if not _junk(parts):
                named.append((parts, info))
        if (
            named
            and all(len(p) > 1 for p, _ in named)
            and len({p[0] for p, _ in named}) == 1
            and named[0][0][0].lower() not in _LAYOUT_DIRS
        ):
            named = [(p[1:], i) for p, i in named]  # drop the single wrapper folder
        self._infos: dict[str, zipfile.ZipInfo] = {}
        for parts, info in named:
            path = "/".join(parts)
            if path in self._infos:
                raise ArchiveError(f"duplicate entry in archive: {path}")
            self._infos[path] = info
        self.files = [Entry(p, i.file_size) for p, i in self._infos.items()]

    def read(self, path: str, max_bytes: int | None = None) -> bytes:
        info = self._infos[path]
        if max_bytes is not None and info.file_size > max_bytes:
            raise ArchiveTooLargeError(f"{path} is larger than {max_bytes} bytes")
        try:
            return self._zip.read(info)
        except (
            zipfile.BadZipFile,
            NotImplementedError,
            RuntimeError,
            EOFError,
            zlib.error,
        ):
            raise ArchiveError(
                f"{path} is corrupt or uses an unsupported method"
            ) from None

    def close(self) -> None:
        self._zip.close()


def split_of(parts: list[str]) -> str | None:
    """train/val/test if a directory component names a split."""
    for part in parts[:-1]:
        if part.lower() in SPLITS:
            return SPLITS[part.lower()]
    return None
