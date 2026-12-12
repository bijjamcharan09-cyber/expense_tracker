"""Comprehensive tests for scripts/backup_db.py fixes (retention, restore safety, Turso export, locking, sanitization)."""
import concurrent.futures
import logging
import os
import sqlite3
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import backup_db


def _create_sample_sqlite_db(db_path: Path, with_wal: bool = False) -> Path:
    conn = sqlite3.connect(str(db_path))
    try:
        if with_wal:
            conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                amount INTEGER NOT NULL
            )
            """
        )
        conn.execute("INSERT INTO users (email) VALUES (?)", ("alice@example.com",))
        conn.execute("INSERT INTO expenses (user_id, amount) VALUES (?, ?)", (1, 2500))
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_cleanup_old_backups_parses_utc_timestamps_and_variants(tmp_path):
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    old_dt = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y%m%d_%H%M%S")
    recent_dt = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y%m%d_%H%M%S")

    old_sqlite = backup_dir / f"expense_tracker_{old_dt}.db"
    old_turso = backup_dir / f"expense_tracker_turso_{old_dt}.db"
    old_unique = backup_dir / f"expense_tracker_{old_dt}_a1b2c3d4.db"
    recent_file = backup_dir / f"expense_tracker_{recent_dt}_11223344.db"
    unrelated_file = backup_dir / "expense_tracker_notes.db"

    for f in (old_sqlite, old_turso, old_unique, recent_file, unrelated_file):
        f.write_bytes(b"data")

    removed = backup_db._cleanup_old_backups(backup_dir, retention_days=7)
    assert removed == 3
    assert not old_sqlite.exists()
    assert not old_turso.exists()
    assert not old_unique.exists()
    assert recent_file.exists()
    assert unrelated_file.exists()


def test_retention_zero_not_overridden_by_env_and_omitted_uses_env(tmp_path, monkeypatch):
    src_db = _create_sample_sqlite_db(tmp_path / "source.db")
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    old_dt = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y%m%d_%H%M%S")
    old_backup = backup_dir / f"expense_tracker_{old_dt}.db"
    old_backup.write_bytes(b"legacy-backup")

    monkeypatch.setenv("BACKUP_RETENTION_DAYS", "1")

    # Explicit retention_days=0 must NOT be overridden by BACKUP_RETENTION_DAYS=1
    res_zero = backup_db.run_backup(
        database_mode="sqlite",
        database_path=str(src_db),
        backup_dir=str(backup_dir),
        retention_days=0,
    )
    assert res_zero["success"] is True
    assert res_zero["expired_removed"] == 0
    assert old_backup.exists()

    # Omitting retention_days (None) honors BACKUP_RETENTION_DAYS=1
    res_env = backup_db.run_backup(
        database_mode="sqlite",
        database_path=str(src_db),
        backup_dir=str(backup_dir),
    )
    assert res_env["success"] is True
    assert res_env["expired_removed"] == 1
    assert not old_backup.exists()


def test_restore_safety_prevents_same_path_and_preserves_target_on_failure(tmp_path, monkeypatch):
    src_db = _create_sample_sqlite_db(tmp_path / "source.db")
    backup_dir = tmp_path / "backups"
    bkp_res = backup_db.run_backup(
        database_mode="sqlite",
        database_path=str(src_db),
        backup_dir=str(backup_dir),
        retention_days=0,
    )
    assert bkp_res["success"] is True
    bkp_path = Path(bkp_res["backup_path"])

    # Same file via non-normalized relative segment must be rejected without damaging backup
    same_via_rel = bkp_path.parent / "." / bkp_path.name
    same_res = backup_db.restore_backup(str(bkp_path), str(same_via_rel))
    assert same_res["success"] is False
    assert "same file" in same_res["error"].lower()
    assert bkp_path.exists()
    assert backup_db.verify_backup(str(bkp_path))["success"] is True

    # Create an existing live target DB that must survive failed restores intact
    existing_target = tmp_path / "live_target.db"
    conn = sqlite3.connect(str(existing_target))
    conn.execute("CREATE TABLE keep_me (val TEXT)")
    conn.execute("INSERT INTO keep_me VALUES ('precious')")
    conn.commit()
    conn.close()
    original_bytes = existing_target.read_bytes()

    # 1. Corrupt source backup -> target must stay untouched
    corrupt_bkp = tmp_path / "corrupt.db"
    corrupt_bkp.write_bytes(b"not-a-sqlite-db")
    res_corrupt = backup_db.restore_backup(str(corrupt_bkp), str(existing_target))
    assert res_corrupt["success"] is False
    assert existing_target.read_bytes() == original_bytes

    # 2. Failure during copy/staging -> target untouched and zero temp files left behind
    def boom_copy(*_args, **_kwargs):
        raise OSError("Simulated disk full during copy")

    monkeypatch.setattr(backup_db.shutil, "copy2", boom_copy)
    res_io_err = backup_db.restore_backup(str(bkp_path), str(existing_target))
    assert res_io_err["success"] is False
    assert existing_target.read_bytes() == original_bytes
    assert list(tmp_path.glob(".restore_*.db.tmp")) == []


def test_restore_atomic_replacement_and_wal_cleanup(tmp_path):
    src_db = _create_sample_sqlite_db(tmp_path / "source.db", with_wal=True)
    bkp_res = backup_db.run_backup(
        database_mode="sqlite",
        database_path=str(src_db),
        backup_dir=str(tmp_path / "backups"),
        retention_days=0,
    )
    assert bkp_res["success"] is True

    target_db = tmp_path / "restored.db"
    stale_wal = Path(f"{target_db}-wal")
    stale_shm = Path(f"{target_db}-shm")
    stale_wal.write_bytes(b"stale-wal-frames")
    stale_shm.write_bytes(b"stale-shm")

    res = backup_db.restore_backup(bkp_res["backup_path"], str(target_db))
    assert res["success"] is True
    assert not stale_wal.exists()
    assert not stale_shm.exists()
    assert res["row_counts"] == {"users": 1, "expenses": 1}


def test_verify_backup_checks_integrity_fk_schema_and_views(tmp_path):
    # 1. Reject 0-byte and non-SQLite files
    empty_file = tmp_path / "empty.db"
    empty_file.write_bytes(b"")
    assert backup_db.verify_backup(str(empty_file))["success"] is False

    bad_header = tmp_path / "text.db"
    bad_header.write_text("hello world", encoding="utf-8")
    assert backup_db.verify_backup(str(bad_header))["success"] is False

    # 2. Reject DB with no user tables
    no_tables = tmp_path / "notables.db"
    c0 = sqlite3.connect(str(no_tables))
    c0.execute("CREATE TABLE temp_drop (x INT)")
    c0.execute("DROP TABLE temp_drop")
    c0.commit()
    c0.close()
    res_no_tbl = backup_db.verify_backup(str(no_tables))
    assert res_no_tbl["success"] is False
    assert res_no_tbl["schema_ok"] is False

    # 3. Reject DB with foreign-key violation
    fk_bad = tmp_path / "fk_bad.db"
    c1 = sqlite3.connect(str(fk_bad))
    c1.execute("PRAGMA foreign_keys = OFF;")
    c1.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    c1.execute("CREATE TABLE child (id INTEGER PRIMARY KEY, pid INTEGER REFERENCES parent(id))")
    c1.execute("INSERT INTO child VALUES (1, 999)")  # Orphaned FK
    c1.commit()
    c1.close()
    res_fk = backup_db.verify_backup(str(fk_bad))
    assert res_fk["success"] is False
    assert res_fk["foreign_keys_ok"] is False

    # 4. Reject DB with broken view
    view_bad = tmp_path / "view_bad.db"
    c2 = sqlite3.connect(str(view_bad))
    c2.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    c2.execute("CREATE VIEW broken_v AS SELECT missing_col FROM items")
    c2.commit()
    c2.close()
    res_view = backup_db.verify_backup(str(view_bad))
    assert res_view["success"] is False


class _TrackingFakeLibsqlConn:
    """Thin wrapper around sqlite3.Connection to simulate libsql and track close()."""

    def __init__(self, inner: sqlite3.Connection):
        self._inner = inner
        self.closed = False

    def execute(self, sql, params=()):
        return self._inner.execute(sql, params)

    def close(self):
        self.closed = True
        self._inner.close()


def test_turso_export_schema_order_quoting_row_counts_and_close(tmp_path, monkeypatch):
    # Create a complex SQLite source simulating Turso with:
    # - FK child table created BEFORE parent table
    # - Quoted / reserved-word / space identifiers ("order", "select", "group name")
    # - View depending on another view (reverse order)
    # - Index and AFTER INSERT trigger (trigger must NOT fire and double-insert during export!)
    turso_backing = tmp_path / "turso_source.db"
    raw = sqlite3.connect(str(turso_backing))
    raw.execute("PRAGMA foreign_keys = OFF;")
    raw.execute(
        """
        CREATE TABLE "order" (
            "id" INTEGER PRIMARY KEY AUTOINCREMENT,
            "user_id" INTEGER NOT NULL REFERENCES "users"("id"),
            "select" TEXT NOT NULL,
            "group name" INTEGER NOT NULL
        )
        """
    )
    raw.execute(
        """
        CREATE TABLE "users" (
            "id" INTEGER PRIMARY KEY AUTOINCREMENT,
            "email" TEXT NOT NULL UNIQUE
        )
        """
    )
    raw.execute('CREATE TABLE "audit_ticks" ("id" INTEGER PRIMARY KEY AUTOINCREMENT, "note" TEXT)')
    raw.execute('CREATE INDEX "idx_order_user" ON "order"("user_id")')
    # Create dependent view first to test multi-pass view dependency resolution
    raw.execute('CREATE VIEW "v_summary" AS SELECT COUNT(*) AS cnt FROM "v_base"')
    raw.execute('CREATE VIEW "v_base" AS SELECT "id", "select" FROM "order"')
    raw.execute(
        """
        CREATE TRIGGER "trg_order_audit" AFTER INSERT ON "order"
        BEGIN
            INSERT INTO "audit_ticks" ("note") VALUES ('tick');
        END
        """
    )
    raw.execute('INSERT INTO "users" ("id", "email") VALUES (10, ?)', ("turso@example.com",))
    raw.execute(
        'INSERT INTO "order" ("id", "user_id", "select", "group name") VALUES (1, 10, ?, ?)',
        ("reserved-val", 42),
    )
    raw.commit()
    raw.close()

    tracked_conns: list[_TrackingFakeLibsqlConn] = []

    def fake_connect(database, auth_token=None):
        inner = sqlite3.connect(str(turso_backing))
        wrapper = _TrackingFakeLibsqlConn(inner)
        tracked_conns.append(wrapper)
        return wrapper

    monkeypatch.setitem(sys.modules, "libsql", types.SimpleNamespace(connect=fake_connect))

    backup_dir = tmp_path / "turso_backups"
    res = backup_db.run_backup(
        database_mode="turso",
        turso_url="libsql://demo.turso.io",
        turso_token="super-secret-turso-token",
        backup_dir=str(backup_dir),
        retention_days=0,
    )
    assert res["success"] is True, res.get("error")
    assert len(tracked_conns) == 1
    assert tracked_conns[0].closed is True

    # Verify exported DB contents: trigger did NOT duplicate audit_ticks rows
    check_conn = sqlite3.connect(res["backup_path"])
    try:
        orders = check_conn.execute('SELECT "id", "user_id", "select", "group name" FROM "order"').fetchall()
        assert orders == [(1, 10, "reserved-val", 42)]
        ticks = check_conn.execute('SELECT COUNT(*) FROM "audit_ticks"').fetchone()[0]
        assert ticks == 1  # Exactly the 1 row from Turso, not 2 from trigger re-firing
        v_cnt = check_conn.execute('SELECT cnt FROM "v_summary"').fetchone()[0]
        assert v_cnt == 1
    finally:
        check_conn.close()


def test_turso_export_fails_loudly_and_redacts_secrets_and_cleans_up(tmp_path, monkeypatch, caplog):
    secret_token = "tok_live_987654321_secret"
    monkeypatch.setenv("TURSO_AUTH_TOKEN", secret_token)

    class _FailingConn:
        def __init__(self):
            self.closed = False

        def execute(self, sql, params=()):
            if "sqlite_master" in sql:
                raise RuntimeError(
                    f"Connection error to libsql://admin:dbpass@host.turso.io/?authToken={secret_token} Bearer {secret_token}"
                )
            return None

        def close(self):
            self.closed = True

    failing_conn = _FailingConn()
    monkeypatch.setitem(
        sys.modules,
        "libsql",
        types.SimpleNamespace(connect=lambda database, auth_token=None: failing_conn),
    )

    backup_dir = tmp_path / "fail_backups"
    with caplog.at_level(logging.ERROR):
        res = backup_db.run_backup(
            database_mode="turso",
            turso_url="libsql://admin:dbpass@host.turso.io",
            turso_token=secret_token,
            backup_dir=str(backup_dir),
            retention_days=0,
        )

    assert res["success"] is False
    assert failing_conn.closed is True
    assert secret_token not in res["error"]
    assert "dbpass" not in res["error"]
    assert "[REDACTED]" in res["error"]
    for rec in caplog.records:
        assert secret_token not in rec.getMessage()
        assert "dbpass" not in rec.getMessage()

    # Zero partial .db or .db.tmp files left behind
    assert list(backup_dir.glob("*.db")) == []
    assert list(backup_dir.glob("*.db.tmp")) == []


def test_turso_export_rejects_broken_ddl_instead_of_ignoring(tmp_path, monkeypatch):
    class _BadDdlConn:
        def __init__(self):
            self.closed = False

        def execute(self, sql, params=()):
            class _Cur:
                def __init__(self, rows):
                    self._rows = rows

                def fetchall(self):
                    return self._rows

                def fetchone(self):
                    return self._rows[0] if self._rows else None

            if "sqlite_master" in sql and "type IN" in sql:
                return _Cur([("table", "bad_tbl", "CREATE TABLE bad_tbl (INVALID SYNTAX HERE")])
            return _Cur([])

        def close(self):
            self.closed = True

    bad_conn = _BadDdlConn()
    monkeypatch.setitem(
        sys.modules,
        "libsql",
        types.SimpleNamespace(connect=lambda database, auth_token=None: bad_conn),
    )

    backup_dir = tmp_path / "bad_ddl_backups"
    res = backup_db.run_backup(
        database_mode="turso",
        turso_url="libsql://demo.turso.io",
        turso_token="tok",
        backup_dir=str(backup_dir),
        retention_days=0,
    )
    assert res["success"] is False
    assert bad_conn.closed is True
    assert list(backup_dir.glob("*.db")) == []
    assert list(backup_dir.glob("*.db.tmp")) == []


def test_sqlite_backup_no_filename_collision_and_concurrent_safety(tmp_path, monkeypatch):
    src_db = _create_sample_sqlite_db(tmp_path / "concurrent.db", with_wal=True)
    backup_dir = tmp_path / "concurrent_backups"

    # Freeze datetime.now so all calls happen in the exact same timestamp second
    fixed_now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(backup_db, "datetime", _FrozenDateTime)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(
                backup_db.run_backup,
                database_mode="sqlite",
                database_path=str(src_db),
                backup_dir=str(backup_dir),
                retention_days=0,
            )
            for _ in range(6)
        ]
        results = [f.result() for f in futures]

    assert all(r["success"] is True for r in results)
    paths = [r["backup_path"] for r in results]
    assert len(set(paths)) == 6
    assert list(backup_dir.glob("*.db.tmp")) == []


def test_partial_file_cleanup_on_sqlite_backup_failure(tmp_path, monkeypatch):
    src_db = _create_sample_sqlite_db(tmp_path / "src.db")
    backup_dir = tmp_path / "err_backups"

    def fail_inspect(*_args, **_kwargs):
        return {"ok": False, "error": "Simulated corruption"}

    monkeypatch.setattr(backup_db, "_inspect_sqlite_database", fail_inspect)

    res = backup_db.run_backup(
        database_mode="sqlite",
        database_path=str(src_db),
        backup_dir=str(backup_dir),
        retention_days=0,
    )
    assert res["success"] is False
    assert list(backup_dir.glob("*.db")) == []
    assert list(backup_dir.glob("*.db.tmp")) == []


def test_cli_backup_verify_and_restore(tmp_path):
    src_db = _create_sample_sqlite_db(tmp_path / "cli_src.db")
    bkp_dir = tmp_path / "cli_backups"
    restored_db = tmp_path / "cli_restored.db"

    script = Path(backup_db.__file__).resolve()

    run_out = subprocess.run(
        [
            sys.executable,
            str(script),
            "--mode",
            "sqlite",
            "--db-path",
            str(src_db),
            "--destination",
            str(bkp_dir),
            "--retention",
            "0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_out.returncode == 0, run_out.stderr
    bkp_files = list(bkp_dir.glob("expense_tracker_*.db"))
    assert len(bkp_files) == 1

    verify_out = subprocess.run(
        [sys.executable, str(script), "--verify", str(bkp_files[0])],
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_out.returncode == 0, verify_out.stderr

    restore_out = subprocess.run(
        [
            sys.executable,
            str(script),
            "--restore",
            str(bkp_files[0]),
            "--target",
            str(restored_db),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert restore_out.returncode == 0, restore_out.stderr
    assert restored_db.exists()
