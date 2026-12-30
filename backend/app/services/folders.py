"""Read-only folder listing for the library folder picker."""
from __future__ import annotations

import os
import re
import stat
import string
from pathlib import Path

MAX_FOLDERS = 1000
_SKIP = {"$recycle.bin", "system volume information", "$windows.~bt", "$windows.~ws"}


def _drives() -> list[dict[str, str]]:
    if os.name != "nt":
        return [{"name": "/", "path": "/"}]
    lister = getattr(os, "listdrives", None)
    if lister is not None:
        roots = list(lister())
    else:
        roots = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
    return [{"name": r, "path": r} for r in roots]


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith(".") or entry.name.lower() in _SKIP:
        return True
    try:
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return True
    return bool(attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM))


def browse(raw: str | None) -> dict:
    text = (raw or "").strip()
    if not text:
        return {"path": "", "parent": None, "folders": _drives(), "truncated": False}
    if "\x00" in text:
        raise ValueError("Invalid folder path")
    # Network shares are reached through mapped drives; never dial an arbitrary server.
    if os.name == "nt" and text.replace("/", "\\").startswith("\\\\"):
        raise ValueError("Pick a mapped drive for network folders, or type the path yourself")
    path = Path(text)
    if not path.is_absolute():
        raise ValueError("Folder path must be absolute")
    path = Path(os.path.normpath(str(path)))
    if os.name == "nt" and not re.fullmatch(r"[A-Za-z]:", path.drive):
        raise ValueError("Pick a folder on a drive letter")
    if not path.is_dir():
        raise ValueError("That folder does not exist")
    folders: list[dict[str, str]] = []
    truncated = False
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if not entry.is_dir() or _hidden(entry):
                        continue
                except OSError:
                    continue
                if len(folders) >= MAX_FOLDERS:
                    truncated = True
                    break
                folders.append({"name": entry.name, "path": str(path / entry.name)})
    except PermissionError as exc:
        raise ValueError("ytarr is not allowed to open that folder") from exc
    except OSError as exc:
        raise ValueError(f"Could not open that folder: {exc.strerror or exc}") from exc
    folders.sort(key=lambda f: f["name"].casefold())
    parent = "" if path.parent == path else str(path.parent)
    return {"path": str(path), "parent": parent, "folders": folders, "truncated": truncated}
