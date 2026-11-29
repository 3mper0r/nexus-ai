"""``nexus-admin``: account administration from the command line (M5, ADR 0031/0034).

    nexus-admin create-user --email you@example.com     # prompts for a password
    nexus-admin create-user --email bot@example.com --no-password
    nexus-admin set-password --email owner@localhost    # activates the bootstrap owner
    nexus-admin list-users

Passwords are read with a hidden prompt, or from stdin with ``--password-stdin``; they
are never accepted as arguments (they would show up in ``ps`` and shell history).
``set-password`` revokes every session of the account.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import func, select

from nexus_api.auth.emails import InvalidEmailError
from nexus_api.auth.passwords import WeakPasswordError
from nexus_api.auth.service import AuthService
from nexus_api.core.config import Settings
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.db.models import Conversation, Document, User


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("New password: ")
    if getpass.getpass("Repeat it: ") != first:
        raise SystemExit("nexus-admin: the passwords do not match")
    return first


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine(settings)
    try:
        sessionmaker = create_sessionmaker(engine)
        auth = AuthService(sessionmaker, settings)
        if args.command == "list-users":
            async with sessionmaker() as session:
                docs = select(func.count()).where(Document.owner_id == User.id).scalar_subquery()
                convs = (
                    select(func.count()).where(Conversation.owner_id == User.id).scalar_subquery()
                )
                rows = (
                    await session.execute(
                        select(User.email, User.password_hash.is_not(None), docs, convs).order_by(
                            User.created_at
                        )
                    )
                ).all()
            for email, active, n_docs, n_convs in rows:
                state = "active" if active else "no password (cannot sign in)"
                print(f"{email}\t{state}\t{n_docs} documents\t{n_convs} conversations")
            return 0
        if args.command == "create-user":
            password = None if args.no_password else _read_password(args.password_stdin)
            await auth.create_user_admin(args.email, password)
            print(f"created {args.email}")
            return 0
        if args.command == "set-password":
            await auth.set_password_admin(args.email, _read_password(args.password_stdin))
            print(f"password set for {args.email}; all its sessions were signed out")
            return 0
    except (InvalidEmailError, WeakPasswordError, LookupError) as exc:
        print(f"nexus-admin: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nexus-admin", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-user", help="create an account (works when sign-up is closed)")
    create.add_argument("--email", required=True)
    create.add_argument("--no-password", action="store_true", help="create it without a password")
    create.add_argument("--password-stdin", action="store_true")
    setpw = sub.add_parser("set-password", help="set a password; signs out all sessions")
    setpw.add_argument("--email", required=True)
    setpw.add_argument("--password-stdin", action="store_true")
    sub.add_parser("list-users", help="accounts with their document and conversation counts")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args, Settings()))


if __name__ == "__main__":
    raise SystemExit(main())
