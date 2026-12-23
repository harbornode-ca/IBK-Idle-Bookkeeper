from __future__ import annotations

import sqlite3
import hashlib
import json
import os
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = "3"


class IncompatibleDatabaseError(RuntimeError):
    pass


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _existing_schema_version(path: Path) -> str | None:
    if not path.is_file() or path.stat().st_size == 0:
        return None
    try:
        with closing(sqlite3.connect(path)) as conn:
            has_meta = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_meta'"
            ).fetchone()
            if not has_meta:
                return None
            row = conn.execute(
                "SELECT value FROM app_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                return None
            required_columns = {
                "users": {"id", "email", "password_hash", "is_platform_admin", "active"},
                "workspaces": {"id", "name"},
                "workspace_memberships": {"user_id", "workspace_id"},
                "auth_sessions": {"token_hash", "csrf_hash", "user_id", "expires_at"},
                "clients": {"id", "workspace_id", "name", "status"},
            }
            if row[0] == SCHEMA_VERSION:
                required_columns["users"].add("must_change_password")
            for table, expected in required_columns.items():
                columns = {
                    column[1]
                    for column in conn.execute(f"PRAGMA table_info({table})")
                }
                if not expected <= columns:
                    return None
            return row[0]
    except sqlite3.DatabaseError:
        return None


def _backup_identity(path: Path) -> str:
    details = []
    for candidate in (path, Path(f"{path}-wal")):
        try:
            stat = candidate.stat()
            details.append(f"{candidate.name}:{stat.st_size}:{stat.st_mtime_ns}")
        except FileNotFoundError:
            details.append(f"{candidate.name}:missing")
    return hashlib.sha256("|".join(details).encode("utf-8")).hexdigest()[:12]


def backup_legacy_data(path: Path, upload_dir: Path | None = None) -> Path:
    """Write a consistent pre-change SQLite snapshot and uploaded files to a ZIP."""
    identity = _backup_identity(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(backup_dir, 0o700)
    except OSError:
        pass
    archive_path = backup_dir / f"ibk-pre-workspaces-{stamp}-{identity}.zip"
    if archive_path.exists():
        return archive_path

    fd, snapshot_name = tempfile.mkstemp(prefix=".ibk-snapshot-", suffix=".db", dir=backup_dir)
    os.close(fd)
    snapshot_path = Path(snapshot_name)
    try:
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(snapshot_path)) as target:
            source.backup(target)
        manifest = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_database": path.name,
            "reason": "Existing database is incompatible with the new workspace schema.",
        }
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot_path, "database/ibk.db")
            archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
            if upload_dir is not None and upload_dir.is_dir():
                resolved_db = path.resolve()
                resolved_archive = archive_path.resolve()
                for source_file in upload_dir.rglob("*"):
                    if not source_file.is_file():
                        continue
                    if source_file.is_symlink() or backup_dir.resolve() in source_file.resolve().parents:
                        continue
                    try:
                        resolved_file = source_file.resolve()
                        if resolved_file == resolved_db or resolved_file == resolved_archive:
                            continue
                        if resolved_file in {
                            Path(f"{path}-wal").resolve(),
                            Path(f"{path}-shm").resolve(),
                        }:
                            continue
                        relative = source_file.relative_to(upload_dir)
                    except (OSError, ValueError):
                        continue
                    archive.write(source_file, f"uploads/{relative.as_posix()}")
        try:
            os.chmod(archive_path, 0o600)
        except OSError:
            pass
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise
    finally:
        snapshot_path.unlink(missing_ok=True)
        Path(f"{snapshot_path}-wal").unlink(missing_ok=True)
        Path(f"{snapshot_path}-shm").unlink(missing_ok=True)
    return archive_path


def _upgrade_v2_to_v3(path: Path) -> None:
    with closing(connect(path)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            columns = {column[1] for column in conn.execute("PRAGMA table_info(users)")}
            if "must_change_password" not in columns:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN must_change_password "
                    "INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1))"
                )
            conn.execute(
                "UPDATE app_meta SET value = ? WHERE key = 'schema_version'",
                (SCHEMA_VERSION,),
            )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def init_db(path: Path, upload_dir: Path | None = None) -> None:
    """Create the current base schema, upgrade v2, or archive and reject old databases."""
    path.parent.mkdir(parents=True, exist_ok=True)
    version = _existing_schema_version(path)
    if version == "2":
        _upgrade_v2_to_v3(path)
    elif version != SCHEMA_VERSION:
        # A non-empty database without the current marker belongs to an older or
        # unknown schema. Never run CREATE IF NOT EXISTS against it: that can
        # leave a partially upgraded database that appears usable.
        has_existing_data = path.is_file() and path.stat().st_size > 0
        if has_existing_data:
            try:
                backup_path = backup_legacy_data(path, upload_dir)
            except Exception as exc:
                raise IncompatibleDatabaseError(
                    f"Database {path} is incompatible and its backup failed; "
                    "the existing database was left untouched."
                ) from exc
            raise IncompatibleDatabaseError(
                f"Database {path} uses an unsupported schema. A backup was saved to "
                f"{backup_path}. Point database-dir at a new, empty directory to start fresh; "
                "existing data is not migrated."
            )
    with closing(connect(path)) as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
