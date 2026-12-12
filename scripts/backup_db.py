#!/usr/bin/env python3
"""Automated database backup and recovery utility.

Supports both SQLite (using .backup() API for WAL-safe copies) and Turso (libSQL export).
Features:
- Configurable backup destination and retention
- Integrity, foreign-key, schema, and row-count verification
- Timestamped, collision-free backup files with concurrency locking
- Atomic temporary-file staging and safe restore replacement
- Safe credential redaction in logs and error messages

Usage:
    python scripts/backup_db.py                    # Run backup with defaults
    python scripts/backup_db.py --destination /backups --retention 7
    python scripts/backup_db.py --restore backup_file.db --target /tmp/restore_test.db
    python scripts/backup_db.py --verify backup_file.db

Environment Variables:
    BACKUP_DIR              Backup destination directory (default: ./backups)
    BACKUP_RETENTION_DAYS   Retention period in days (default: 7, 0 disables cleanup)
    DATABASE_MODE           'sqlite' or 'turso'
    DATABASE_PATH           SQLite database path (when mode=sqlite)
    TURSO_DATABASE_URL      Turso database URL (when mode=turso)
    TURSO_AUTH_TOKEN        Turso auth token (when mode=turso)
"""
import argparse
import contextlib
import hashlib
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from dotenv import load_dotenv
load_dotenv(BASE_DIR / ".env", override=True)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)

SQLITE_HEADER = b"SQLite format 3\x00"
_BACKUP_FILENAME_RE = re.compile(
    r"^expense_tracker_(?:turso_)?(\d{8}_\d{6})(?:_[0-9a-fA-F]+)?$"
)
_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s:]+:[^/@\s]+)@")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"\b(auth_?token|turso_?auth_?token|secret_?key|api_?key|password|passwd|secret|token)\b(\s*[:=]\s*)([^\s,;\"'&]+)",
    re.IGNORECASE,
)

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _get_thread_lock(backup_dir: Path) -> threading.Lock:
    key = str(backup_dir.resolve())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def _backup_lock(backup_dir: Path):
    """Serialize concurrent backup runs targeting the same backup directory."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    thread_lock = _get_thread_lock(backup_dir)
    lock_file_path = backup_dir / ".backup.lock"

    with thread_lock:
        fh = open(lock_file_path, "a+b")
        try:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _sanitize_message(message: str, *secrets_to_redact: str) -> str:
    """Ensure authentication tokens, URL credentials, and secrets are never exposed."""
    if message is None:
        return ""
    text = str(message)
    if not text:
        return ""

    candidates = [s for s in secrets_to_redact if s]
    env_token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if env_token:
        candidates.append(env_token)
    env_secret = os.getenv("SECRET_KEY", "").strip()
    if env_secret and len(env_secret) >= 8:
        candidates.append(env_secret)

    for secret in candidates:
        if secret in text:
            text = text.replace(secret, "[REDACTED]")

    text = _URL_CREDENTIALS_RE.sub(r"\1[REDACTED]@", text)
    text = _BEARER_RE.sub(r"\1[REDACTED]", text)
    text = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", text)
    return text


def _quote_ident(identifier: str) -> str:
    """Safely double-quote a SQLite table or column identifier."""
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("SQL identifier must be a non-empty string")
    if "\x00" in identifier:
        raise ValueError("SQL identifier cannot contain NUL bytes")
    return '"' + identifier.replace('"', '""') + '"'


def _unlink_sqlite_with_sidecars(db_path: Path) -> None:
    """Remove a SQLite file and any -wal, -shm, or -journal sidecar files."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{db_path}{suffix}") if suffix else db_path
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def _calculate_checksum(file_path: Path) -> str:
    """Calculate SHA256 checksum of a file."""
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def _inspect_sqlite_database(
    db_path: Path,
    require_schema: bool = False,
) -> dict:
    """Inspect a SQLite file for header validity, integrity, FKs, schema, and row counts."""
    if not db_path.exists() or not db_path.is_file():
        return {"ok": False, "error": f"Database file not found: {db_path}"}

    size_bytes = db_path.stat().st_size
    if size_bytes < len(SQLITE_HEADER):
        return {"ok": False, "error": "File is empty or too small to be a valid SQLite database"}

    with open(db_path, "rb") as f:
        header = f.read(len(SQLITE_HEADER))
    if header != SQLITE_HEADER:
        return {"ok": False, "error": "Invalid SQLite file header"}

    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        conn.execute("PRAGMA foreign_keys = ON;")

        integrity_rows = conn.execute("PRAGMA integrity_check;").fetchall()
        integrity_ok = (
            len(integrity_rows) == 1
            and str(integrity_rows[0][0]).lower() == "ok"
        )
        if not integrity_ok:
            details = "; ".join(str(r[0]) for r in integrity_rows[:5])
            return {
                "ok": False,
                "integrity_ok": False,
                "foreign_keys_ok": False,
                "schema_ok": False,
                "error": f"PRAGMA integrity_check failed: {details}",
            }

        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        foreign_keys_ok = len(fk_violations) == 0
        if not foreign_keys_ok:
            return {
                "ok": False,
                "integrity_ok": True,
                "foreign_keys_ok": False,
                "schema_ok": False,
                "error": f"Foreign key check failed with {len(fk_violations)} violation(s)",
            }

        schema_rows = conn.execute(
            "SELECT type, name FROM sqlite_master "
            "WHERE type IN ('table', 'index', 'view', 'trigger') "
            "AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type, name"
        ).fetchall()

        tables: list[str] = []
        views: list[str] = []
        schema_objects: list[tuple[str, str]] = []
        for obj_type, obj_name in schema_rows:
            schema_objects.append((obj_type, obj_name))
            if obj_type == "table":
                tables.append(obj_name)
            elif obj_type == "view":
                views.append(obj_name)

        if require_schema and not tables:
            return {
                "ok": False,
                "integrity_ok": True,
                "foreign_keys_ok": True,
                "schema_ok": False,
                "error": "Database schema contains no user tables",
            }

        row_counts: dict[str, int] = {}
        for table_name in tables:
            row = conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(table_name)}").fetchone()
            row_counts[table_name] = int(row[0]) if row else 0

        for view_name in views:
            conn.execute(f"SELECT * FROM {_quote_ident(view_name)} LIMIT 0").fetchall()

        return {
            "ok": True,
            "integrity_ok": True,
            "foreign_keys_ok": True,
            "schema_ok": True,
            "table_count": len(tables),
            "row_counts": row_counts,
            "schema_objects": schema_objects,
            "size_bytes": size_bytes,
        }
    except Exception as exc:
        safe_err = _sanitize_message(str(exc))
        logger.error("Database verification failed for %s: %s", db_path, safe_err)
        return {
            "ok": False,
            "integrity_ok": False,
            "foreign_keys_ok": False,
            "schema_ok": False,
            "error": safe_err,
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _verify_sqlite_integrity(db_path: Path) -> bool:
    """Verify SQLite database integrity, foreign keys, and readable schema."""
    return bool(_inspect_sqlite_database(db_path).get("ok"))


def _build_unique_backup_paths(backup_dir: Path, prefix: str) -> tuple[Path, Path]:
    """Generate unique temporary staging and final backup paths inside backup_dir."""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    while True:
        suffix = secrets.token_hex(4)
        final_path = backup_dir / f"{prefix}_{timestamp}_{suffix}.db"
        temp_path = backup_dir / f".tmp_{prefix}_{timestamp}_{suffix}.db.tmp"
        if not final_path.exists() and not temp_path.exists():
            return temp_path, final_path


def _extract_table_row_counts(conn) -> dict[str, int]:
    """Read row counts for all non-internal tables from an open SQLite connection."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        tname = row[0] if isinstance(row, (tuple, list)) else row["name"]
        cnt_row = conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(tname)}").fetchone()
        counts[tname] = int(cnt_row[0]) if cnt_row else 0
    return counts


def _backup_sqlite(source_path: Path, backup_dir: Path) -> Path:
    """Create a WAL-safe backup of SQLite database using .backup() API."""
    with _backup_lock(backup_dir):
        temp_path, backup_path = _build_unique_backup_paths(backup_dir, "expense_tracker")
        source_conn = None
        backup_conn = None

        try:
            # Open source in read-only mode to guarantee no modifications
            source_uri = f"file:{source_path.resolve().as_posix()}?mode=ro"
            source_conn = sqlite3.connect(source_uri, uri=True, timeout=30.0)
            source_conn.row_factory = sqlite3.Row
            expected_counts = _extract_table_row_counts(source_conn)

            backup_conn = sqlite3.connect(str(temp_path), timeout=30.0)
            source_conn.backup(backup_conn)
            backup_conn.close()
            backup_conn = None
            source_conn.close()
            source_conn = None

            inspect = _inspect_sqlite_database(temp_path)
            if not inspect["ok"]:
                raise RuntimeError(inspect.get("error") or "Backup integrity check failed")
            if inspect["row_counts"] != expected_counts:
                raise RuntimeError(
                    f"Backup row-count verification failed: expected={expected_counts}, actual={inspect['row_counts']}"
                )

            os.replace(temp_path, backup_path)
            checksum = _calculate_checksum(backup_path)
            logger.info("SQLite backup created: %s (checksum: %s)", backup_path.name, checksum[:16])
            return backup_path

        except Exception as exc:
            safe_msg = _sanitize_message(str(exc))
            raise RuntimeError(f"SQLite backup failed: {safe_msg}") from None
        finally:
            for c in (backup_conn, source_conn):
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass
            if temp_path.exists() or Path(f"{temp_path}-wal").exists() or Path(f"{temp_path}-shm").exists():
                _unlink_sqlite_with_sidecars(temp_path)


def _apply_view_ddls(local_conn: sqlite3.Connection, view_ddls: list[tuple[str, str]]) -> None:
    """Apply CREATE VIEW statements across passes to resolve view-on-view dependencies."""
    pending = list(view_ddls)
    while pending:
        next_pending = []
        last_error = None
        progressed = False
        for name, sql in pending:
            try:
                local_conn.execute(sql)
                progressed = True
            except Exception as exc:
                last_error = exc
                next_pending.append((name, sql))
        if not next_pending:
            break
        if not progressed:
            raise RuntimeError(
                f"Failed to create view(s) {[n for n, _ in next_pending]}: {last_error}"
            ) from None
        pending = next_pending


def _backup_turso(url: str, token: str, backup_dir: Path) -> Path:
    """Create a backup of Turso database using libsql export."""
    try:
        import libsql
    except ImportError:
        raise RuntimeError("libsql driver not installed. Install with: pip install libsql")

    with _backup_lock(backup_dir):
        temp_path, backup_path = _build_unique_backup_paths(backup_dir, "expense_tracker_turso")
        conn = None
        local_conn = None

        try:
            conn = libsql.connect(database=url, auth_token=token or None)
            local_conn = sqlite3.connect(str(temp_path), timeout=30.0)

            # Disable FK checks during raw DDL + table copy so table order cannot break inserts;
            # FK integrity is strictly verified after all rows are loaded.
            local_conn.execute("PRAGMA foreign_keys = OFF;")

            schema_rows = conn.execute(
                "SELECT type, name, sql FROM sqlite_master "
                "WHERE type IN ('table', 'index', 'view', 'trigger') "
                "AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                "ORDER BY rowid"
            ).fetchall()

            table_ddls: list[tuple[str, str]] = []
            index_ddls: list[tuple[str, str]] = []
            view_ddls: list[tuple[str, str]] = []
            trigger_ddls: list[tuple[str, str]] = []
            expected_schema_objects: list[tuple[str, str]] = []

            for row in schema_rows:
                obj_type = row[0] if isinstance(row, (tuple, list)) else row["type"]
                obj_name = row[1] if isinstance(row, (tuple, list)) else row["name"]
                sql = row[2] if isinstance(row, (tuple, list)) else row["sql"]
                if not sql:
                    continue
                if obj_type == "table" and sql.strip().upper().startswith("CREATE VIRTUAL TABLE"):
                    raise RuntimeError(f"Unsupported virtual table in Turso schema: {obj_name}")

                expected_schema_objects.append((obj_type, obj_name))
                if obj_type == "table":
                    table_ddls.append((obj_name, sql))
                elif obj_type == "index":
                    index_ddls.append((obj_name, sql))
                elif obj_type == "view":
                    view_ddls.append((obj_name, sql))
                elif obj_type == "trigger":
                    trigger_ddls.append((obj_name, sql))

            # Phase 1: Tables first
            for obj_name, sql in table_ddls:
                local_conn.execute(sql)

            # Phase 2: Data export for each table (explicit quoted columns and table names)
            expected_row_counts: dict[str, int] = {}
            for table_name, _ in table_ddls:
                q_table = _quote_ident(table_name)
                col_info = conn.execute(f"PRAGMA table_info({q_table})").fetchall()
                columns = [c[1] if isinstance(c, (tuple, list)) else c["name"] for c in col_info]
                if not columns:
                    raise RuntimeError(f"Table '{table_name}' has no inspectable columns")

                q_cols = ", ".join(_quote_ident(c) for c in columns)
                src_count_row = conn.execute(f"SELECT COUNT(*) FROM {q_table}").fetchone()
                src_count = int(src_count_row[0]) if src_count_row else 0
                expected_row_counts[table_name] = src_count

                data_rows = conn.execute(f"SELECT {q_cols} FROM {q_table}").fetchall()
                if len(data_rows) != src_count:
                    raise RuntimeError(
                        f"Turso read mismatch on table '{table_name}': COUNT(*)={src_count}, fetched={len(data_rows)}"
                    )

                if data_rows:
                    placeholders = ", ".join(["?"] * len(columns))
                    insert_sql = f"INSERT INTO {q_table} ({q_cols}) VALUES ({placeholders})"
                    for data_row in data_rows:
                        values = [
                            data_row[c] if hasattr(data_row, "keys") else data_row[i]
                            for i, c in enumerate(columns)
                        ]
                        local_conn.execute(insert_sql, values)

            # Preserve sqlite_sequence values if present on source and local DB
            src_seq_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
            ).fetchone()
            local_seq_exists = local_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
            ).fetchone()
            if src_seq_exists and local_seq_exists:
                seq_rows = conn.execute('SELECT "name", "seq" FROM "sqlite_sequence"').fetchall()
                local_conn.execute('DELETE FROM "sqlite_sequence"')
                for srow in seq_rows:
                    sname = srow[0] if isinstance(srow, (tuple, list)) else srow["name"]
                    sval = srow[1] if isinstance(srow, (tuple, list)) else srow["seq"]
                    local_conn.execute(
                        'INSERT INTO "sqlite_sequence" ("name", "seq") VALUES (?, ?)',
                        (sname, sval),
                    )

            # Phase 3: Indexes -> Views -> Triggers (strictly after data load)
            for _, sql in index_ddls:
                local_conn.execute(sql)
            _apply_view_ddls(local_conn, view_ddls)
            for _, sql in trigger_ddls:
                local_conn.execute(sql)

            local_conn.commit()
            local_conn.close()
            local_conn = None
            conn.close()
            conn = None

            # Phase 4: Verify integrity, FKs, schema objects, and source vs backup row counts
            inspect = _inspect_sqlite_database(temp_path)
            if not inspect["ok"]:
                raise RuntimeError(inspect.get("error") or "Turso backup integrity check failed")

            if inspect["row_counts"] != expected_row_counts:
                raise RuntimeError(
                    f"Row count mismatch between Turso and backup: "
                    f"source={expected_row_counts}, backup={inspect['row_counts']}"
                )

            if sorted(inspect["schema_objects"]) != sorted(expected_schema_objects):
                raise RuntimeError("Schema object mismatch between Turso and backup")

            os.replace(temp_path, backup_path)
            checksum = _calculate_checksum(backup_path)
            logger.info("Turso backup created: %s (checksum: %s)", backup_path.name, checksum[:16])
            return backup_path

        except Exception as exc:
            safe_msg = _sanitize_message(str(exc), token)
            raise RuntimeError(f"Turso backup failed: {safe_msg}") from None
        finally:
            for c in (local_conn, conn):
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass
            if temp_path.exists() or Path(f"{temp_path}-wal").exists() or Path(f"{temp_path}-shm").exists():
                _unlink_sqlite_with_sidecars(temp_path)


def _parse_backup_timestamp_utc(filename_stem: str) -> datetime | None:
    """Extract UTC-aware datetime from a backup filename stem, or None if unrecognized."""
    match = _BACKUP_FILENAME_RE.match(filename_stem)
    if not match:
        return None
    ts_str = match.group(1)
    return datetime.strptime(ts_str, "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)


def _cleanup_old_backups(backup_dir: Path, retention_days: int) -> int:
    """Remove backup files older than retention period (0 disables cleanup)."""
    if retention_days <= 0:
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    removed = 0

    for backup_file in backup_dir.glob("expense_tracker_*.db"):
        if not backup_file.is_file():
            continue
        file_time = _parse_backup_timestamp_utc(backup_file.stem)
        if file_time is None:
            continue
        if file_time < cutoff:
            try:
                backup_file.unlink()
                removed += 1
                logger.info("Removed expired backup: %s", backup_file.name)
            except OSError as exc:
                logger.warning("Failed to remove expired backup %s: %s", backup_file.name, exc)

    return removed


def _resolve_retention_days(retention_days: int | None) -> int:
    """Resolve explicit retention_days (preserving 0) or BACKUP_RETENTION_DAYS env var."""
    if retention_days is None:
        raw_env = os.getenv("BACKUP_RETENTION_DAYS", "").strip()
        if not raw_env:
            resolved = 7
        else:
            try:
                resolved = int(raw_env)
            except ValueError:
                raise ValueError(f"Invalid BACKUP_RETENTION_DAYS value: {raw_env!r}") from None
    else:
        resolved = int(retention_days)

    if resolved < 0:
        raise ValueError("retention_days must be 0 or greater")
    return resolved


def run_backup(
    database_mode: str = None,
    database_path: str = None,
    turso_url: str = None,
    turso_token: str = None,
    backup_dir: str = None,
    retention_days: int | None = None,
) -> dict:
    """Run a database backup with verification.

    Returns:
        dict with keys: success, backup_path, checksum, error
    """
    database_mode = database_mode or os.getenv("DATABASE_MODE", "sqlite")
    raw_backup_dir = backup_dir or os.getenv("BACKUP_DIR", "").strip() or str(BASE_DIR / "backups")
    backup_dir_path = Path(raw_backup_dir)

    try:
        resolved_retention = _resolve_retention_days(retention_days)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}

    # Create backup directory
    backup_dir_path.mkdir(parents=True, exist_ok=True)

    # Validate configuration
    if database_mode == "sqlite":
        database_path = (
            database_path
            or os.getenv("DATABASE_PATH")
            or os.getenv("SQLITE_DATABASE_PATH")
            or "data/tracker.db"
        )
        source_path = Path(database_path)
        if not source_path.is_absolute():
            source_path = BASE_DIR / source_path
        if not source_path.exists():
            return {"success": False, "error": f"Source database not found: {source_path}"}

        logger.info("Starting SQLite backup from %s", source_path)
        try:
            backup_path = _backup_sqlite(source_path, backup_dir_path)
            checksum = _calculate_checksum(backup_path)
            removed = _cleanup_old_backups(backup_dir_path, resolved_retention)
            logger.info("Cleaned up %d expired backups", removed)
            return {
                "success": True,
                "backup_path": str(backup_path),
                "checksum": checksum,
                "expired_removed": removed,
            }
        except Exception as exc:
            safe_err = _sanitize_message(str(exc))
            logger.error("Backup failed: %s", safe_err)
            return {"success": False, "error": safe_err}

    elif database_mode == "turso":
        turso_url = (turso_url or os.getenv("TURSO_DATABASE_URL", "")).strip()
        turso_token = (turso_token or os.getenv("TURSO_AUTH_TOKEN", "")).strip()

        if not turso_url:
            return {"success": False, "error": "TURSO_DATABASE_URL not configured"}

        logger.info("Starting Turso backup from %s", _sanitize_message(turso_url, turso_token))
        try:
            backup_path = _backup_turso(turso_url, turso_token, backup_dir_path)
            checksum = _calculate_checksum(backup_path)
            removed = _cleanup_old_backups(backup_dir_path, resolved_retention)
            logger.info("Cleaned up %d expired backups", removed)
            return {
                "success": True,
                "backup_path": str(backup_path),
                "checksum": checksum,
                "expired_removed": removed,
            }
        except Exception as exc:
            safe_err = _sanitize_message(str(exc), turso_token)
            logger.error("Backup failed: %s", safe_err)
            return {"success": False, "error": safe_err}

    else:
        return {"success": False, "error": f"Unsupported DATABASE_MODE: {database_mode}"}


def verify_backup(backup_path: str) -> dict:
    """Verify a backup file's integrity, foreign keys, schema, and checksum."""
    path = Path(backup_path)
    if not path.exists() or not path.is_file():
        return {"success": False, "error": f"Backup file not found: {backup_path}"}

    try:
        checksum = _calculate_checksum(path)
        inspect = _inspect_sqlite_database(path, require_schema=True)
        if not inspect["ok"]:
            return {
                "success": False,
                "checksum": checksum,
                "integrity_ok": bool(inspect.get("integrity_ok", False)),
                "foreign_keys_ok": bool(inspect.get("foreign_keys_ok", False)),
                "schema_ok": bool(inspect.get("schema_ok", False)),
                "size_bytes": path.stat().st_size,
                "error": inspect.get("error", "Backup verification failed"),
            }

        return {
            "success": True,
            "checksum": checksum,
            "integrity_ok": True,
            "foreign_keys_ok": True,
            "schema_ok": True,
            "table_count": inspect["table_count"],
            "row_counts": inspect["row_counts"],
            "size_bytes": inspect["size_bytes"],
        }
    except Exception as exc:
        safe_err = _sanitize_message(str(exc))
        return {"success": False, "error": f"Verification failed: {safe_err}"}


def restore_backup(backup_path: str, target_path: str) -> dict:
    """Safely restore a backup to target_path using temporary staging and atomic replacement."""
    source = Path(backup_path)
    target = Path(target_path)

    if not source.exists() or not source.is_file():
        return {"success": False, "error": f"Backup file not found: {backup_path}"}
    if target.exists() and target.is_dir():
        return {"success": False, "error": f"Target path is a directory: {target_path}"}

    if source.resolve() == target.resolve():
        return {"success": False, "error": "Source backup path and target path cannot be the same file."}

    # Verify source thoroughly before staging
    source_verify = verify_backup(str(source))
    if not source_verify["success"]:
        return {
            "success": False,
            "error": f"Backup verification failed: {source_verify.get('error')}",
        }

    source_inspect = _inspect_sqlite_database(source, require_schema=True)
    if not source_inspect["ok"]:
        return {
            "success": False,
            "error": f"Backup verification failed: {source_inspect.get('error')}",
        }

    temp_target: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".restore_", suffix=".db.tmp", dir=str(target.parent))
        os.close(fd)
        temp_target = Path(tmp_name)

        shutil.copy2(source, temp_target)

        restored_verify = verify_backup(str(temp_target))
        if not restored_verify["success"]:
            return {
                "success": False,
                "error": f"Restored copy failed verification: {restored_verify.get('error')}",
            }
        if restored_verify["checksum"] != source_verify["checksum"]:
            return {"success": False, "error": "Restored copy checksum mismatch"}

        restored_inspect = _inspect_sqlite_database(temp_target, require_schema=True)
        if not restored_inspect["ok"]:
            return {"success": False, "error": restored_inspect.get("error", "Restored inspection failed")}
        if restored_inspect["row_counts"] != source_inspect["row_counts"]:
            return {"success": False, "error": "Restored copy row counts do not match source backup"}
        if restored_inspect["schema_objects"] != source_inspect["schema_objects"]:
            return {"success": False, "error": "Restored copy schema does not match source backup"}

        # Atomic replacement preserves original target on any prior failure
        os.replace(temp_target, target)
        temp_target = None

        # Clear any stale WAL/SHM sidecar files belonging to a previously replaced target
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{target}{suffix}")
            try:
                sidecar.unlink(missing_ok=True)
            except OSError:
                pass

        logger.info("Backup restored to %s (checksum: %s)", target, restored_verify["checksum"][:16])
        return {
            "success": True,
            "target_path": str(target),
            "checksum": restored_verify["checksum"],
            "table_count": restored_verify["table_count"],
            "row_counts": restored_verify["row_counts"],
        }
    except Exception as exc:
        safe_err = _sanitize_message(str(exc))
        return {"success": False, "error": f"Restore failed: {safe_err}"}
    finally:
        if temp_target is not None:
            _unlink_sqlite_with_sidecars(temp_target)


def main():
    parser = argparse.ArgumentParser(description="Expense Tracker Database Backup & Recovery")
    parser.add_argument("--destination", "-d", help="Backup destination directory")
    parser.add_argument("--retention", "-r", type=int, help="Retention period in days")
    parser.add_argument("--mode", choices=["sqlite", "turso"], help="Database mode")
    parser.add_argument("--db-path", help="SQLite database path")
    parser.add_argument("--turso-url", help="Turso database URL")
    parser.add_argument("--turso-token", help="Turso auth token")
    parser.add_argument("--restore", help="Restore backup file to target")
    parser.add_argument("--target", help="Target path for restore")
    parser.add_argument("--verify", help="Verify backup file integrity")

    args = parser.parse_args()

    if args.verify:
        result = verify_backup(args.verify)
        if result["success"]:
            print(f"[OK] Backup verified: {args.verify}")
            print(f"  Checksum: {result['checksum']}")
            print(f"  Size: {result['size_bytes']} bytes")
            sys.exit(0)
        else:
            print(f"[ERROR] Backup verification failed: {result['error']}")
            sys.exit(1)

    if args.restore:
        if not args.target:
            print("Error: --target required for restore")
            sys.exit(1)
        result = restore_backup(args.restore, args.target)
        if result["success"]:
            print(f"[OK] Restored to {result['target_path']}")
            print(f"  Checksum: {result['checksum']}")
            sys.exit(0)
        else:
            print(f"[ERROR] Restore failed: {result['error']}")
            sys.exit(1)

    # Run backup
    result = run_backup(
        database_mode=args.mode,
        database_path=args.db_path,
        turso_url=args.turso_url,
        turso_token=args.turso_token,
        backup_dir=args.destination,
        retention_days=args.retention,
    )

    if result["success"]:
        print(f"[OK] Backup completed: {result['backup_path']}")
        print(f"  Checksum: {result['checksum']}")
        if result.get("expired_removed"):
            print(f"  Expired backups removed: {result['expired_removed']}")
        sys.exit(0)
    else:
        print(f"[ERROR] Backup failed: {result['error']}")
        sys.exit(1)


if __name__ == "__main__":
    main()
