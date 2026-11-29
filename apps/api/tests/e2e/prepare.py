"""Prepare the browser end-to-end environment (M5): a throwaway ``<db>_e2e`` database,
migrated to head, and a generated PDF fixture (no binary fixtures in the repository).

    uv run --env-file ../../.env python -m tests.e2e.prepare <pdf output path>

Refuses any database name that does not end in ``_e2e``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import asyncpg
from alembic import command

from nexus_api.core.config import Settings
from nexus_api.evaluation.pdf import make_pdf
from tests.integration.conftest import alembic_config

HANDBOOK = [
    [
        "Halvorsen Handbook, page 1: Customer records are kept for three years "
        "after the contract ends."
    ],
    ["Halvorsen Handbook, page 2: Expired records are deleted automatically every night."],
    ["Halvorsen Handbook, page 3: Employees receive 28 days of paid annual leave."],
]


async def _recreate(settings: Settings, name: str) -> None:
    connection = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


def main() -> None:
    base = Settings()
    name = base.postgres_db if base.postgres_db.endswith("_e2e") else f"{base.postgres_db}_e2e"
    if not name.endswith("_e2e") or not name.replace("_", "").isalnum():
        raise SystemExit(f"refusing to recreate database {name!r}")
    # Connect to the configured database to drop and create the e2e one, like the
    # integration suite does for its <db>_test database.
    asyncio.run(_recreate(base, name))
    command.upgrade(alembic_config(base.model_copy(update={"postgres_db": name})), "head")
    output = Path(sys.argv[1] if len(sys.argv) > 1 else "handbook.pdf")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(make_pdf(HANDBOOK))
    print(f"e2e database {name} ready; fixture {output}")


if __name__ == "__main__":
    main()
