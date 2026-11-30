"""TEST ONLY (M6 audit F13, ADR 0040): run inside the API container by
deploy/acceptance.sh, with the container's own database credential. Prints one line per
attempted operation: REFUSED (privilege error, as required), ALLOWED or OTHER <sqlstate>.
"""

import asyncio
import os

import asyncpg

ADMIN = os.environ["ADMIN_ROLE"]  # the administrator's name (not secret)
FORBIDDEN = [
    ("create table", "CREATE TABLE intruder (id int)"),
    ("alter table", "ALTER TABLE documents ADD COLUMN intruder int"),
    ("drop table", "DROP TABLE messages"),
    ("truncate", "TRUNCATE documents"),
    ("create index", "CREATE INDEX intruder ON documents (filename)"),
    ("temporary table", "CREATE TEMP TABLE intruder (id int)"),
    ("create schema", "CREATE SCHEMA intruder"),
    ("create function", "CREATE FUNCTION public.intruder() RETURNS int LANGUAGE sql AS 'SELECT 1'"),
    ("create extension", "CREATE EXTENSION IF NOT EXISTS pg_trgm"),
    ("create role", "CREATE ROLE intruder"),
    ("create database", "CREATE DATABASE intruder"),
    ("become superuser", "ALTER ROLE CURRENT_USER SUPERUSER"),
    ("program execution", "COPY documents TO PROGRAM 'id'"),
    ("server file read (COPY)", "COPY documents FROM '/etc/passwd'"),
    ("server file read (function)", "SELECT pg_read_file('/etc/passwd')"),
    ("server file import", "SELECT lo_import('/etc/passwd')"),
    ("server directory listing", "SELECT pg_ls_dir('.')"),
    ("server settings", "ALTER SYSTEM SET log_statement = 'none'"),
    ("load library", "LOAD 'plpgsql'"),
    ("assume owner role", "SET ROLE nexus_owner"),
    ("assume administrator", f'SET ROLE "{ADMIN}"'),
    ("session authorization", f'SET SESSION AUTHORIZATION "{ADMIN}"'),
    ("grant itself the owner role", "GRANT nexus_owner TO CURRENT_USER"),
    ("read migration table", "SELECT * FROM alembic_version"),
    ("create large object", "SELECT lo_create(0)"),
    ("create large object (legacy)", "SELECT lo_creat(-1)"),
]


async def main() -> None:
    def connect(database: str) -> asyncpg.Connection:
        return asyncpg.connect(
            host=os.environ["POSTGRES_HOST"],
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            database=database,
        )

    # The maintenance databases are closed to the application roles (audit R1).
    for other in ("postgres", "template1"):
        try:
            await (await connect(other)).close()
            print("ALLOWED", f"connect to {other}")
        except asyncpg.InsufficientPrivilegeError:
            print("REFUSED", f"connect to {other}")
        except asyncpg.PostgresError as error:
            print("OTHER", f"connect to {other}", error.sqlstate)
    conn = await connect(os.environ["POSTGRES_DB"])
    try:
        print("USER", await conn.fetchval("SELECT current_user"))
        print("READ", await conn.fetchval("SELECT count(*) >= 0 FROM documents"))
        for label, sql in FORBIDDEN:
            try:
                await conn.execute(sql)
                print("ALLOWED", label)
            except asyncpg.InsufficientPrivilegeError:
                print("REFUSED", label)
            except asyncpg.PostgresError as error:
                print("OTHER", label, error.sqlstate)
    finally:
        await conn.close()


asyncio.run(main())
