"""SQLAlchemy engine factory for voicetest storage."""

import logging
from typing import Any
from typing import cast

from sqlalchemy import Connection
from sqlalchemy import Engine
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from voicetest.config import get_db_path
from voicetest.storage.duckdb import DuckDBSessionMaker
from voicetest.storage.models import Base


logger = logging.getLogger(__name__)

# Ordered list of schema migrations. Each is (version, description, sql, verify_sql).
# sql can be a single string or a list of strings (executed in order).
# Append-only — never reorder or remove entries. Version numbers must be sequential.
# verify_sql: a SELECT that returns a row if the migration was truly applied.
_MIGRATIONS: list[tuple[int, str, str | list[str], str]] = [
    (
        1,
        "Add tests_paths to agents",
        "ALTER TABLE agents ADD COLUMN tests_paths JSON",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'agents' AND column_name = 'tests_paths'",
    ),
    (
        2,
        "Add call_id to results and make test_case_id nullable",
        [
            "ALTER TABLE results ADD COLUMN call_id VARCHAR",
            "ALTER TABLE results ALTER COLUMN test_case_id DROP NOT NULL",
        ],
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'call_id'",
    ),
    (
        3,
        "Add audio_metrics_json to results",
        "ALTER TABLE results ADD COLUMN audio_metrics_json JSON",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'audio_metrics_json'",
    ),
    (
        4,
        "Add source_kind to results",
        [
            "ALTER TABLE results ADD COLUMN source_kind VARCHAR",
            "UPDATE results SET source_kind = 'imported' WHERE status = 'imported'",
            "UPDATE results SET source_kind = 'simulated' WHERE source_kind IS NULL",
        ],
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'source_kind'",
    ),
    (
        5,
        "Add test_id to calls",
        "ALTER TABLE calls ADD COLUMN test_id VARCHAR",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'calls' AND column_name = 'test_id'",
    ),
    (
        6,
        "Add judge_input, events_json, and voicetest_version to results",
        [
            "ALTER TABLE results ADD COLUMN judge_input VARCHAR DEFAULT 'transcript'",
            "ALTER TABLE results ADD COLUMN events_json JSON",
            "ALTER TABLE results ADD COLUMN voicetest_version VARCHAR",
        ],
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'events_json'",
    ),
    (
        7,
        "Add start_speaker to agents",
        "ALTER TABLE agents ADD COLUMN start_speaker VARCHAR",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'agents' AND column_name = 'start_speaker'",
    ),
    (
        8,
        "Add current_version_id to agents",
        "ALTER TABLE agents ADD COLUMN current_version_id VARCHAR",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'agents' AND column_name = 'current_version_id'",
    ),
    (
        9,
        "Add agent_version_id, metrics_config_hash and purpose to runs",
        [
            "ALTER TABLE runs ADD COLUMN agent_version_id VARCHAR",
            "ALTER TABLE runs ADD COLUMN metrics_config_hash VARCHAR",
            "ALTER TABLE runs ADD COLUMN purpose VARCHAR",
        ],
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'runs' AND column_name = 'purpose'",
    ),
    (
        10,
        "Backfill runs.purpose from their results",
        [
            "UPDATE runs SET purpose = 'test' WHERE purpose IS NULL AND EXISTS ("
            "SELECT 1 FROM results WHERE results.run_id = runs.id "
            "AND results.test_case_id IS NOT NULL)",
            "UPDATE runs SET purpose = 'live' WHERE purpose IS NULL AND EXISTS ("
            "SELECT 1 FROM results WHERE results.run_id = runs.id AND results.call_id IS NOT NULL)",
            "UPDATE runs SET purpose = 'import' WHERE purpose IS NULL "
            "AND EXISTS (SELECT 1 FROM results WHERE results.run_id = runs.id) "
            "AND NOT EXISTS (SELECT 1 FROM results WHERE results.run_id = runs.id "
            "AND (results.source_kind IS NULL OR results.source_kind <> 'imported'))",
        ],
        "SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM runs WHERE purpose IS NULL AND ("
        "EXISTS (SELECT 1 FROM results WHERE results.run_id = runs.id "
        "AND (results.test_case_id IS NOT NULL OR results.call_id IS NOT NULL)) "
        "OR (EXISTS (SELECT 1 FROM results WHERE results.run_id = runs.id) "
        "AND NOT EXISTS (SELECT 1 FROM results WHERE results.run_id = runs.id "
        "AND (results.source_kind IS NULL OR results.source_kind <> 'imported')))))",
    ),
    (
        11,
        "Add dynamic_variables, source_result_id and call_ref to results",
        [
            "ALTER TABLE results ADD COLUMN dynamic_variables JSON",
            "ALTER TABLE results ADD COLUMN source_result_id VARCHAR",
            "ALTER TABLE results ADD COLUMN call_ref VARCHAR",
        ],
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'call_ref'",
    ),
    (
        12,
        "Add agent_version_id to calls",
        "ALTER TABLE calls ADD COLUMN agent_version_id VARCHAR",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'calls' AND column_name = 'agent_version_id'",
    ),
    (
        13,
        "Add dynamic_variables_hash to results",
        "ALTER TABLE results ADD COLUMN dynamic_variables_hash VARCHAR",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'dynamic_variables_hash'",
    ),
    (
        14,
        "Add source_metadata to results",
        "ALTER TABLE results ADD COLUMN source_metadata JSON",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'source_metadata'",
    ),
    (
        15,
        "Add repeat_index to results",
        "ALTER TABLE results ADD COLUMN repeat_index INTEGER",
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'results' AND column_name = 'repeat_index'",
    ),
]


def _ensure_schema_version_table(conn: Connection) -> None:
    """Create the schema_version table if it doesn't exist."""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            "version INTEGER PRIMARY KEY, "
            "description VARCHAR NOT NULL, "
            "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
            ")"
        )
    )


def _get_current_version(conn: Connection) -> int:
    """Get the highest applied migration version, or 0 if none."""
    result = conn.execute(text("SELECT COALESCE(MAX(version), 0) FROM schema_version"))
    return cast(int, result.scalar())


def _stamp_current(conn: Connection) -> None:
    """Mark all migrations as applied without running them.

    Used on fresh databases where create_all already built the full schema."""
    for version, description, _sql, _verify in _MIGRATIONS:
        conn.execute(
            text("INSERT INTO schema_version (version, description) VALUES (:v, :d)"),
            {"v": version, "d": description},
        )


def _has_table(conn: Connection, table_name: str) -> bool:
    """Check if a table exists via INFORMATION_SCHEMA."""
    result = conn.execute(
        text("SELECT 1 FROM information_schema.tables WHERE table_name = :t"),
        {"t": table_name},
    )
    return result.fetchone() is not None


def _verified(engine: Engine, verify_sql: str) -> bool:
    try:
        with engine.connect() as conn:
            return conn.execute(text(verify_sql)).fetchone() is not None
    except SQLAlchemyError:
        return False


def _migrate_schema(engine: Engine) -> None:
    """Run pending schema migrations.

    Tracks applied migrations in a schema_version table. Each migration runs
    exactly once, in order. Supports arbitrary SQL — not just ADD COLUMN."""
    with engine.begin() as conn:
        has_data_tables = _has_table(conn, "agents")

        _ensure_schema_version_table(conn)

        if not has_data_tables:
            logger.info("Fresh database — stamping %d migration(s)", len(_MIGRATIONS))
            _stamp_current(conn)
            return

        current = _get_current_version(conn)

    phantoms = {
        version
        for version, _description, _sql, verify_sql in _MIGRATIONS
        if version <= current and not _verified(engine, verify_sql)
    }
    if phantoms:
        with engine.begin() as conn:
            for version, description, _sql, _verify in _MIGRATIONS:
                if version in phantoms:
                    logger.warning(
                        "Phantom migration %d detected (%s) — re-running", version, description
                    )
                    conn.execute(
                        text("DELETE FROM schema_version WHERE version = :v"), {"v": version}
                    )

    pending = [m for m in _MIGRATIONS if m[0] > current or m[0] in phantoms]

    if not pending:
        logger.info("Schema up to date at version %d", current)
        return

    # DuckDB cannot commit an ALTER that follows an UPDATE on the same table
    # within one transaction, so each migration commits on its own.
    logger.info("Running %d pending migration(s) from version %d", len(pending), current)
    for version, description, sql, _verify in pending:
        logger.info("Migration %d: %s", version, description)
        statements = sql if isinstance(sql, list) else [sql]
        with engine.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))
            conn.execute(
                text("INSERT INTO schema_version (version, description) VALUES (:v, :d)"),
                {"v": version, "d": description},
            )
    logger.info("Migrations complete — now at version %d", pending[-1][0])


def is_duckdb_url(url: str | URL | None) -> bool:
    if not url:
        return True
    return make_url(url).get_backend_name() == "duckdb"


def create_db_engine(url: str | None = None) -> Engine:
    if not url:
        db_path = get_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        url = f"duckdb:///{db_path}"

    # Pool strategy by backend:
    # - Neon (serverless Postgres): NullPool — Neon drops idle SSL connections
    #   and pools externally, so SQLAlchemy's pool accumulates dead connections.
    # - DuckDB (embedded): QueuePool with pool_size=1, max_overflow=0.
    #   DuckDB's C extension isn't thread-safe on a single connection and
    #   segfaults under concurrent access. A single-slot pool ensures only
    #   one thread holds the connection at a time — the pool blocks other
    #   threads until the connection is returned.
    # - Other (e.g. Postgres): default QueuePool with pre-ping and recycling.
    use_nullpool = "neon" in url.lower() or "pooler_mode" in url.lower()
    is_duckdb = is_duckdb_url(url)

    pool_kwargs: dict[str, Any] = {"echo": False}
    if use_nullpool:
        pool_kwargs["poolclass"] = NullPool
    elif is_duckdb:
        pool_kwargs["pool_size"] = 1
        pool_kwargs["max_overflow"] = 0
    else:
        pool_kwargs["pool_pre_ping"] = True
        pool_kwargs["pool_recycle"] = 300

    engine = create_engine(url, **pool_kwargs)

    # Migrate BEFORE create_all so ALTERs run against the existing schema
    _migrate_schema(engine)
    Base.metadata.create_all(engine)
    return engine


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    if is_duckdb_url(engine.url):
        return DuckDBSessionMaker(bind=engine)
    return sessionmaker(bind=engine)
