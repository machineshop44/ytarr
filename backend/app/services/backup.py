"""System backup / restore for config.yaml + SQLite DB (Arr-style)."""

from __future__ import annotations

import re
import shutil
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import config_file_path, get_config


def backup_dir() -> Path:
    root = Path(get_config().data_dir) / "backups"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _resolve_db_path(data_dir: Path) -> Path:
    db_path = data_dir / "ytarr.db"
    if db_path.exists():
        return db_path
    for cand in data_dir.glob("*.db"):
        return cand
    return db_path


def _snapshot_sqlite(db_path: Path, dest: Path) -> None:
    """Consistent snapshot that includes WAL pages (unlike a raw file copy)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=60)
    try:
        dst = sqlite3.connect(str(dest), timeout=60)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


def create_backup() -> dict[str, Any]:
    cfg = get_config()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = backup_dir() / f"ytarr-backup-{stamp}.zip"
    config_path = config_file_path()
    data_dir = Path(cfg.data_dir)
    db_path = _resolve_db_path(data_dir)
    snap: Path | None = None

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if config_path.exists():
            zf.write(config_path, arcname="config.yaml")
        if db_path.exists():
            snap = data_dir / f".ytarr-backup-snap-{stamp}.db"
            _snapshot_sqlite(db_path, snap)
            zf.write(snap, arcname=db_path.name)
        meta = f"created={stamp}\nconfig={config_path}\ndb={db_path}\nsnapshot=sqlite3.backup\n"
        zf.writestr("backup.txt", meta)

    if snap is not None:
        try:
            snap.unlink(missing_ok=True)
        except OSError:
            pass

    return {
        "ok": True,
        "path": str(dest),
        "name": dest.name,
        "size": dest.stat().st_size,
    }


def list_backups() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for p in sorted(backup_dir().glob("ytarr-backup-*.zip"), reverse=True):
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "size": p.stat().st_size,
                "mtime": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return items


# Restore limits. ytarr's own backups hold config.yaml, one SQLite DB and backup.txt.
MAX_BACKUP_ENTRIES = 50
MAX_CONFIG_BYTES = 5 * 1024 * 1024
MAX_DB_BYTES = 2 * 1024 * 1024 * 1024
MAX_TOTAL_BYTES = MAX_DB_BYTES + MAX_CONFIG_BYTES + 1024 * 1024
_ALLOWED_MEMBER = re.compile(r"^(config\.yaml|backup\.txt|[A-Za-z0-9._-]+\.db)$")
_COPY_CHUNK = 1024 * 1024


def _validated_members(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Check every entry (zip-slip, allowlist, counts, sizes) before anything is written."""
    infos = zf.infolist()
    if len(infos) > MAX_BACKUP_ENTRIES:
        raise ValueError(f"Backup has too many entries ({len(infos)} > {MAX_BACKUP_ENTRIES}).")
    members: dict[str, zipfile.ZipInfo] = {}
    total = 0
    for info in infos:
        name = info.filename
        # Only plain top-level names are allowed: no folders, .., absolute paths or drive letters.
        if (
            not name
            or name.startswith(("/", "\\"))
            or "\\" in name
            or "/" in name
            or ".." in name
            or ":" in name
            or not _ALLOWED_MEMBER.match(name)
        ):
            raise ValueError(f"Backup contains an unexpected entry: {name!r}")
        if info.flag_bits & 0x1:
            raise ValueError("Encrypted backup entries are not supported.")
        limit = MAX_CONFIG_BYTES if name == "config.yaml" else MAX_DB_BYTES if name.endswith(".db") else 1024 * 1024
        if info.file_size > limit:
            raise ValueError(f"Backup entry {name!r} is too large.")
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise ValueError("Backup is too large.")
        if name in members:
            raise ValueError(f"Backup contains duplicate entry: {name!r}")
        members[name] = info
    return members


def _extract_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path, limit: int) -> None:
    """Stream one member to dest, enforcing the size limit on actual bytes written."""
    written = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(info, "r") as src_f, dest.open("wb") as out:
        while True:
            chunk = src_f.read(_COPY_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                out.close()
                dest.unlink(missing_ok=True)
                raise ValueError(f"Backup entry {info.filename!r} is too large.")
            out.write(chunk)


def _check_config_file(path: Path) -> None:
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("Backup config.yaml is not valid.") from exc
    if data is not None and not isinstance(data, dict):
        raise ValueError("Backup config.yaml is not valid.")


def _check_sqlite_file(path: Path) -> None:
    with path.open("rb") as fh:
        header = fh.read(16)
    if header != b"SQLite format 3\x00":
        raise ValueError("Backup database is not a SQLite database.")
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=60)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
    except sqlite3.DatabaseError as exc:
        raise ValueError("Backup database failed its integrity check.") from exc
    finally:
        conn.close()
    if not row or str(row[0]).lower() != "ok":
        raise ValueError("Backup database failed its integrity check.")


def restore_backup(name: str) -> dict[str, Any]:
    """Restore config/DB from a zip. Disposes the live engine; restart required."""
    safe = Path(name).name
    src = backup_dir() / safe
    if not src.exists():
        raise FileNotFoundError(f"Backup not found: {safe}")
    cfg = get_config()
    config_path = config_file_path()
    data_dir = Path(cfg.data_dir)
    restored: list[str] = []

    # Stop using the live SQLite connection before replacing files
    try:
        from .. import db as db_mod

        db_mod.SessionLocal.close_all()
        db_mod.engine.dispose()
    except Exception:
        pass

    with zipfile.ZipFile(src, "r") as zf:
        members = _validated_members(zf)
        staged: list[tuple[Path, Path, str]] = []  # (tmp, target, label)
        try:
            if "config.yaml" in members:
                tmp = data_dir / "config.restore.yaml"
                _extract_member(zf, members["config.yaml"], tmp, MAX_CONFIG_BYTES)
                _check_config_file(tmp)
                staged.append((tmp, config_path, "config.yaml"))
            for n, info in members.items():
                if n.endswith(".db"):
                    target = data_dir / n
                    tmp = data_dir / f"{n}.restore"
                    _extract_member(zf, info, tmp, MAX_DB_BYTES)
                    _check_sqlite_file(tmp)
                    staged.append((tmp, target, n))
            if not staged:
                raise ValueError("Backup does not contain config.yaml or a database.")
            for tmp, target, label in staged:
                if label.endswith(".db"):
                    # Drop stale WAL so the restored main DB is authoritative
                    for suffix in ("-wal", "-shm"):
                        side = Path(str(target) + suffix)
                        try:
                            side.unlink(missing_ok=True)
                        except OSError:
                            pass
                shutil.move(str(tmp), str(target))
                restored.append(label)
        finally:
            for tmp, _target, _label in staged:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
    return {
        "ok": True,
        "restored": restored,
        "restart_required": True,
        "message": "Restore complete — Quit ytarr fully and restart before using the app.",
    }
