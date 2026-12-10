import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

EXPECTED_TABLES = {
    "alembic_version",
    "assessment_jobs",
    "notifications",
    "tool_runs",
}

EXPECTED_INDEXES = {
    "ix_assessment_jobs_status",
    "ix_notifications_job_id",
    "ix_notifications_status",
    "uq_notifications_job_id",
    "ix_tool_runs_activity_id",
    "ix_tool_runs_job_id",
    "ix_tool_runs_status",
    "uq_tool_runs_job_id_operation_key",
    "uq_tool_runs_active_route_poll",
}


def run_alembic(*arguments: str, database_url: str) -> None:
    """Run Alembic as users do and isolate async driver worker threads."""
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        check=False,
        capture_output=True,
        env=environment,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_initial_migration_upgrades_and_matches_metadata() -> None:
    artifact_directory = Path(".test-artifacts")
    artifact_directory.mkdir(exist_ok=True)
    database_path = artifact_directory / f"migration-{uuid4()}.db"
    database_url = f"sqlite+aiosqlite:///{database_path.resolve().as_posix()}"

    try:
        run_alembic("upgrade", "head", database_url=database_url)
        run_alembic("check", database_url=database_url)

        with closing(sqlite3.connect(database_path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }

        assert tables == EXPECTED_TABLES
        assert indexes == EXPECTED_INDEXES

        run_alembic("downgrade", "base", database_url=database_url)

        with closing(sqlite3.connect(database_path)) as connection:
            remaining_domain_tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name != 'alembic_version'"
                ).fetchall()
            }

        assert remaining_domain_tables == set()
    finally:
        database_path.unlink(missing_ok=True)
        try:
            artifact_directory.rmdir()
        except OSError:
            pass
