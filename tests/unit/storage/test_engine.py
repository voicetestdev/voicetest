"""Tests for SQLAlchemy engine factory."""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest
from sqlalchemy import Column
from sqlalchemy import Engine
from sqlalchemy import MetaData
from sqlalchemy import Table
from sqlalchemy import create_engine
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from voicetest.storage.engine import _get_current_version
from voicetest.storage.engine import _migrate_schema
from voicetest.storage.engine import create_db_engine
from voicetest.storage.engine import get_session_factory
from voicetest.storage.models import Agent
from voicetest.storage.models import Base


class TestNeonPoolSelection:
    """Tests for NullPool vs QueuePool selection based on URL."""

    def test_neon_url_uses_nullpool(self, tmp_path, monkeypatch):
        """Neon URLs should use NullPool to avoid stale pooled connections."""
        # Use SQLite as a stand-in for PostgreSQL (avoids needing a real Neon DB)
        # but verify pool selection logic by inspecting the URL-based branch.

        with patch("voicetest.storage.engine.create_engine") as mock_create:
            mock_engine = mock_create.return_value
            mock_engine.begin.return_value.__enter__ = lambda s: s
            mock_engine.begin.return_value.__exit__ = lambda s, *a: None

            with (
                patch("voicetest.storage.engine._migrate_schema"),
                patch("voicetest.storage.engine.Base"),
            ):
                create_db_engine("postgresql://user:pass@ep-cool.neon.tech/db")

            _, kwargs = mock_create.call_args
            assert kwargs.get("poolclass") is NullPool
            assert "pool_pre_ping" not in kwargs

    def test_duckdb_url_uses_queuepool(self, tmp_path):
        """DuckDB URLs should use QueuePool with pre-ping and recycle."""
        db_path = tmp_path / "pool_test.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        # DuckDB engine should NOT use NullPool
        assert not isinstance(engine.pool, NullPool)

    def test_pooler_mode_url_uses_nullpool(self, tmp_path):
        """URLs with pooler_mode should use NullPool."""

        with patch("voicetest.storage.engine.create_engine") as mock_create:
            mock_engine = mock_create.return_value
            mock_engine.begin.return_value.__enter__ = lambda s: s
            mock_engine.begin.return_value.__exit__ = lambda s, *a: None

            with (
                patch("voicetest.storage.engine._migrate_schema"),
                patch("voicetest.storage.engine.Base"),
            ):
                create_db_engine("postgresql://user:pass@host/db?pooler_mode=transaction")

            _, kwargs = mock_create.call_args
            assert kwargs.get("poolclass") is NullPool


class TestCreateDbEngine:
    """Tests for create_db_engine factory function."""

    def test_create_duckdb_engine_with_path(self, tmp_path):
        db_path = tmp_path / "test.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        assert engine is not None
        assert isinstance(engine, Engine)
        assert db_path.exists()

    def test_create_duckdb_engine_default_path(self, tmp_path, monkeypatch):
        db_path = tmp_path / "data.duckdb"
        monkeypatch.setenv("VOICETEST_DB_PATH", str(db_path))

        engine = create_db_engine()

        assert engine is not None
        assert db_path.exists()

    def test_engine_creates_schema(self, tmp_path):
        db_path = tmp_path / "schema.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        inspector = inspect(engine)
        tables = inspector.get_table_names()

        assert "agents" in tables
        assert "test_cases" in tables
        assert "runs" in tables
        assert "results" in tables

    def test_engine_from_database_url_env(self, tmp_path, monkeypatch):
        db_path = tmp_path / "env.duckdb"
        monkeypatch.setenv("VOICETEST_DATABASE_URL", f"duckdb:///{db_path}")

        engine = create_db_engine(os.environ.get("VOICETEST_DATABASE_URL"))

        assert engine is not None
        assert db_path.exists()

    def test_engine_allows_crud_operations(self, tmp_path):
        db_path = tmp_path / "crud.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        with Session(engine) as session:
            agent = Agent(
                id="test-agent",
                name="Test Agent",
                source_type="test",
            )
            session.add(agent)
            session.commit()

            loaded = session.get(Agent, "test-agent")
            assert loaded is not None
            assert loaded.name == "Test Agent"


class TestGetSessionFactory:
    """Tests for get_session_factory function."""

    def test_returns_sessionmaker(self, tmp_path):
        db_path = tmp_path / "session.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        factory = get_session_factory(engine)

        assert factory is not None
        assert isinstance(factory, sessionmaker)

    def test_session_factory_creates_sessions(self, tmp_path):
        db_path = tmp_path / "session2.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")
        factory = get_session_factory(engine)

        session = factory()

        assert session is not None
        assert isinstance(session, Session)
        session.close()

    def test_sessions_share_engine(self, tmp_path):
        db_path = tmp_path / "shared.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")
        factory = get_session_factory(engine)

        with factory() as session1:
            agent = Agent(id="shared-agent", name="Shared", source_type="test")
            session1.add(agent)
            session1.commit()

        with factory() as session2:
            loaded = session2.get(Agent, "shared-agent")
            assert loaded is not None
            assert loaded.name == "Shared"


class TestMigrateSchema:
    """Tests for versioned schema migrations."""

    def test_migrates_old_db_without_schema_version_table(self, tmp_path):
        """Reproduces the real upgrade path: existing DB with agents table
        but no schema_version table and no tests_paths column."""
        db_path = tmp_path / "legacy.duckdb"
        engine = create_engine(f"duckdb:///{db_path}")

        # Create old schema — agents table exists but no schema_version, no tests_paths
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE agents ("
                    "id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, "
                    "source_type VARCHAR NOT NULL, "
                    "source_path VARCHAR, "
                    "graph_json VARCHAR, "
                    "metrics_config JSON, "
                    "user_id VARCHAR, "
                    "created_at TIMESTAMP, "
                    "updated_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE results ("
                    "id VARCHAR PRIMARY KEY, "
                    "run_id VARCHAR NOT NULL, "
                    "test_case_id VARCHAR NOT NULL, "
                    "test_name VARCHAR, "
                    "status VARCHAR, "
                    "duration_ms INTEGER, "
                    "turn_count INTEGER, "
                    "end_reason VARCHAR, "
                    "error_message VARCHAR, "
                    "transcript_json JSON, "
                    "metrics_json JSON, "
                    "nodes_visited JSON, "
                    "tools_called JSON, "
                    "models_used JSON, "
                    "created_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE runs ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR NOT NULL, "
                    "started_at TIMESTAMP, "
                    "completed_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE calls ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR, "
                    "room_name VARCHAR, "
                    "status VARCHAR"
                    ")"
                )
            )
            # Insert a row so we can verify data survives migration
            conn.execute(
                text(
                    "INSERT INTO agents (id, name, source_type) "
                    "VALUES ('a1', 'Old Agent', 'retell')"
                )
            )

        # This is what happens on server startup — should NOT error
        _migrate_schema(engine)

        with engine.begin() as conn:
            # tests_paths column should exist
            result = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'agents' AND column_name = 'tests_paths'"
                )
            )
            assert result.fetchone() is not None

            # Existing data should survive
            result = conn.execute(text("SELECT name FROM agents WHERE id = 'a1'"))
            assert result.scalar() == "Old Agent"

            # Migration should be recorded
            version = _get_current_version(conn)
            assert version == 15

    def test_runs_pending_migration_on_old_schema(self, tmp_path):
        db_path = tmp_path / "old.duckdb"
        engine = create_engine(f"duckdb:///{db_path}")

        # Simulate a pre-migration DB: has schema_version at 0 but no tests_paths column
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE agents ("
                    "id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, "
                    "source_type VARCHAR NOT NULL, "
                    "source_path VARCHAR, "
                    "graph_json VARCHAR, "
                    "metrics_config JSON, "
                    "user_id VARCHAR, "
                    "created_at TIMESTAMP, "
                    "updated_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE results ("
                    "id VARCHAR PRIMARY KEY, "
                    "run_id VARCHAR NOT NULL, "
                    "test_case_id VARCHAR NOT NULL, "
                    "test_name VARCHAR, "
                    "status VARCHAR, "
                    "created_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE runs ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR NOT NULL, "
                    "started_at TIMESTAMP, "
                    "completed_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE calls ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR, "
                    "room_name VARCHAR, "
                    "status VARCHAR"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE schema_version ("
                    "version INTEGER PRIMARY KEY, "
                    "description VARCHAR NOT NULL, "
                    "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                    ")"
                )
            )

        _migrate_schema(engine)

        # Column should now exist
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'agents' AND column_name = 'tests_paths'"
                )
            )
            assert result.fetchone() is not None

            # Migration should be recorded
            version = _get_current_version(conn)
            assert version == 15

    def test_source_kind_backfill(self, tmp_path):
        """Migration 4 adds source_kind and backfills from the status marker."""
        db_path = tmp_path / "source_kind.duckdb"
        engine = create_engine(f"duckdb:///{db_path}")

        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE agents ("
                    "id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, "
                    "source_type VARCHAR NOT NULL"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE results ("
                    "id VARCHAR PRIMARY KEY, "
                    "run_id VARCHAR NOT NULL, "
                    "test_case_id VARCHAR NOT NULL, "
                    "test_name VARCHAR, "
                    "status VARCHAR, "
                    "created_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE runs ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR NOT NULL, "
                    "started_at TIMESTAMP, "
                    "completed_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE calls ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR, "
                    "room_name VARCHAR, "
                    "status VARCHAR"
                    ")"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO results (id, run_id, test_case_id, status) VALUES "
                    "('r1', 'run1', 'tc1', 'imported'), "
                    "('r2', 'run1', 'tc2', 'pass')"
                )
            )

        _migrate_schema(engine)

        with engine.begin() as conn:
            imported = conn.execute(
                text("SELECT source_kind FROM results WHERE id = 'r1'")
            ).scalar()
            passed = conn.execute(text("SELECT source_kind FROM results WHERE id = 'r2'")).scalar()
            assert imported == "imported"
            assert passed == "simulated"

    def test_judge_input_backfill(self, tmp_path):
        """Migration 6 adds judge_input, events_json, and voicetest_version to results.

        Prior results were transcript-judged; their voicetest version is unknown."""
        db_path = tmp_path / "judge_input.duckdb"
        engine = create_engine(f"duckdb:///{db_path}")

        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE agents ("
                    "id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, "
                    "source_type VARCHAR NOT NULL"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE results ("
                    "id VARCHAR PRIMARY KEY, "
                    "run_id VARCHAR NOT NULL, "
                    "test_case_id VARCHAR NOT NULL, "
                    "test_name VARCHAR, "
                    "status VARCHAR, "
                    "created_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE runs ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR NOT NULL, "
                    "started_at TIMESTAMP, "
                    "completed_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE calls ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR, "
                    "room_name VARCHAR, "
                    "status VARCHAR"
                    ")"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO results (id, run_id, test_case_id, status) "
                    "VALUES ('r1', 'run1', 'tc1', 'pass')"
                )
            )

        _migrate_schema(engine)

        with engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT judge_input, events_json, voicetest_version "
                    "FROM results WHERE id = 'r1'"
                )
            ).one()
            assert row.judge_input == "transcript"
            assert row.events_json is None
            assert row.voicetest_version is None

    def test_tracks_version(self, tmp_path):
        db_path = tmp_path / "versioned.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        with engine.begin() as conn:
            version = _get_current_version(conn)
            assert version >= 1

    def test_idempotent(self, tmp_path):
        db_path = tmp_path / "idem.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        _migrate_schema(engine)
        _migrate_schema(engine)

        with engine.begin() as conn:
            result = conn.execute(text("SELECT COUNT(*) FROM schema_version"))
            count = result.scalar()
            # Each migration recorded exactly once, not duplicated
            assert count is not None
            assert count >= 1

    def test_logs_migration_activity(self, tmp_path, caplog):
        """Migration should log when running pending migrations."""
        db_path = tmp_path / "logged.duckdb"
        engine = create_engine(f"duckdb:///{db_path}")

        # Create old schema — triggers actual migration run
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE agents ("
                    "id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, "
                    "source_type VARCHAR NOT NULL"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE results ("
                    "id VARCHAR PRIMARY KEY, "
                    "run_id VARCHAR NOT NULL, "
                    "test_case_id VARCHAR NOT NULL, "
                    "test_name VARCHAR, "
                    "status VARCHAR, "
                    "created_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE runs ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR NOT NULL, "
                    "started_at TIMESTAMP, "
                    "completed_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE calls ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR, "
                    "room_name VARCHAR, "
                    "status VARCHAR"
                    ")"
                )
            )

        with caplog.at_level("INFO", logger="voicetest.storage.engine"):
            _migrate_schema(engine)

        assert "Migration 1" in caplog.text
        assert "Migration 2" in caplog.text

    def test_recovers_from_phantom_migration(self, tmp_path):
        """If schema_version says migration ran but the column is missing, re-run it."""
        db_path = tmp_path / "phantom.duckdb"
        engine = create_engine(f"duckdb:///{db_path}")

        # Create old schema with schema_version stamped but column missing
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE agents ("
                    "id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, "
                    "source_type VARCHAR NOT NULL"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE results ("
                    "id VARCHAR PRIMARY KEY, "
                    "run_id VARCHAR NOT NULL, "
                    "test_case_id VARCHAR NOT NULL, "
                    "test_name VARCHAR, "
                    "status VARCHAR, "
                    "created_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE runs ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR NOT NULL, "
                    "started_at TIMESTAMP, "
                    "completed_at TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE calls ("
                    "id VARCHAR PRIMARY KEY, "
                    "agent_id VARCHAR, "
                    "room_name VARCHAR, "
                    "status VARCHAR"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE schema_version ("
                    "version INTEGER PRIMARY KEY, "
                    "description VARCHAR NOT NULL, "
                    "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                    ")"
                )
            )
            # Stamp migration 1 WITHOUT running the ALTER TABLE
            conn.execute(
                text(
                    "INSERT INTO schema_version (version, description) "
                    "VALUES (1, 'Add tests_paths to agents')"
                )
            )

        _migrate_schema(engine)

        # Column should exist despite the phantom stamp
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'agents' AND column_name = 'tests_paths'"
                )
            )
            assert result.fetchone() is not None

    def test_skips_already_applied(self, tmp_path):
        db_path = tmp_path / "skip.duckdb"
        engine = create_db_engine(f"duckdb:///{db_path}")

        with engine.begin() as conn:
            v1 = _get_current_version(conn)

        # Run again
        _migrate_schema(engine)

        with engine.begin() as conn:
            v2 = _get_current_version(conn)

        assert v1 == v2


_STRESS_SCRIPT = str(Path(__file__).parent / "_concurrent_stress.py")


class TestDuckDBConcurrency:
    """Concurrent DuckDB access must not segfault.

    DuckDB's C extension isn't thread-safe on a single connection.
    The engine factory uses QueuePool(pool_size=1, max_overflow=0) to
    ensure only one thread holds the connection at a time.

    Runs in a subprocess so a segfault doesn't kill the test runner.
    """

    def test_concurrent_reads_and_writes_survive(self, tmp_path):
        """8 threads (4 readers + 4 writers) hammering DuckDB concurrently."""
        db_path = tmp_path / "concurrent.duckdb"
        result = subprocess.run(
            [sys.executable, _STRESS_SCRIPT, str(db_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        if result.returncode < 0:
            signal_num = -result.returncode
            pytest.fail(
                f"Subprocess killed by signal {signal_num} "
                f"(SIGSEGV=11). DuckDB concurrent access is not serialized.\n"
                f"stderr: {result.stderr}"
            )
        elif result.returncode != 0:
            pytest.fail(
                f"Subprocess exited with code {result.returncode}.\nstderr: {result.stderr}"
            )


_V7_COLUMNS_ADDED_LATER = {
    "agents": {"current_version_id"},
    "runs": {"agent_version_id", "metrics_config_hash", "purpose"},
    "results": {
        "dynamic_variables",
        "source_result_id",
        "call_ref",
        "dynamic_variables_hash",
        "source_metadata",
        "repeat_index",
    },
    "calls": {"agent_version_id"},
}
_V7_TABLES = ("agents", "test_cases", "runs", "calls", "results")


def _create_v7_database(url: str) -> Engine:
    engine = create_engine(url)
    v7 = MetaData()
    for name in _V7_TABLES:
        table = Base.metadata.tables[name]
        dropped = _V7_COLUMNS_ADDED_LATER.get(name, set())
        Table(
            name,
            v7,
            *[
                Column(c.name, c.type, primary_key=c.primary_key)
                for c in table.columns
                if c.name not in dropped
            ],
        )
    v7.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE schema_version (version INTEGER PRIMARY KEY, "
                "description VARCHAR NOT NULL, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
        )
        for version in range(1, 8):
            conn.execute(
                text("INSERT INTO schema_version (version, description) VALUES (:v, 'old')"),
                {"v": version},
            )
        conn.execute(text("INSERT INTO agents (id, name, source_type) VALUES ('a1', 'A', 'x')"))
        for run_id in ("r_test", "r_live", "r_import", "r_mixed", "r_empty"):
            conn.execute(text("INSERT INTO runs (id, agent_id) VALUES (:r, 'a1')"), {"r": run_id})
        rows = [
            ("x1", "r_test", "tc1", None, "simulated"),
            ("x2", "r_live", None, "call1", "live"),
            ("x3", "r_import", None, None, "imported"),
            ("x4", "r_import", None, None, "imported"),
            ("x5", "r_mixed", None, None, "imported"),
            ("x6", "r_mixed", None, None, "simulated"),
        ]
        for result_id, run_id, test_case_id, call_id, source_kind in rows:
            conn.execute(
                text(
                    "INSERT INTO results (id, run_id, test_case_id, call_id, source_kind) "
                    "VALUES (:id, :run, :tc, :call, :kind)"
                ),
                {
                    "id": result_id,
                    "run": run_id,
                    "tc": test_case_id,
                    "call": call_id,
                    "kind": source_kind,
                },
            )
    return engine


def _schema(engine: Engine) -> dict[str, set[str]]:
    schema: dict[str, set[str]] = {}
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT table_name, column_name FROM information_schema.columns")
        ).all()
    for table, column in rows:
        schema.setdefault(table, set()).add(column)
    return schema


class TestVersioningMigrations:
    def test_migrates_v7_database_to_latest(self, tmp_path):
        url = f"duckdb:///{tmp_path / 'v7.duckdb'}"
        _create_v7_database(url).dispose()

        engine = create_db_engine(url)

        with engine.begin() as conn:
            assert _get_current_version(conn) == 15
            purposes = dict(conn.execute(text("SELECT id, purpose FROM runs")).all())
        assert purposes == {
            "r_test": "test",
            "r_live": "live",
            "r_import": "import",
            "r_mixed": None,
            "r_empty": None,
        }

    def test_skipped_purpose_backfill_is_rerun(self, tmp_path):
        url = f"duckdb:///{tmp_path / 'v7.duckdb'}"
        _create_v7_database(url).dispose()
        create_db_engine(url).dispose()
        engine = create_engine(url)
        with engine.begin() as conn:
            conn.execute(text("UPDATE runs SET purpose = NULL"))
        engine.dispose()

        engine = create_db_engine(url)

        with engine.begin() as conn:
            purposes = dict(conn.execute(text("SELECT id, purpose FROM runs")).all())
        assert purposes["r_test"] == "test"
        assert purposes["r_import"] == "import"
        assert purposes["r_mixed"] is None

    def test_migrated_schema_matches_fresh_schema(self, tmp_path):
        url = f"duckdb:///{tmp_path / 'v7.duckdb'}"
        _create_v7_database(url).dispose()
        migrated = create_db_engine(url)
        fresh = create_db_engine(f"duckdb:///{tmp_path / 'fresh.duckdb'}")

        assert _schema(migrated) == _schema(fresh)
        assert {"agent_versions", "findings", "fix_loops", "guidelines"} <= set(_schema(fresh))
