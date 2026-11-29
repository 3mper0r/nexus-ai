"""Security mutation testing (M5 audit): prove the security tests can actually fail.

Each mutant removes exactly one security check (an owner filter, the CSRF check, the
router guard, session revocation, the absolute lifetime, the per-user cap, MCP scoping)
and runs the security suites. A mutant must be KILLED (some test fails). A SURVIVED
mutant means a check could be deleted without any test noticing.

    make security-mutants                 # all mutants (about 30-40 minutes)
    make security-mutants ARGS="M06 M15"  # selected mutants

Safety:
* Tests run through the normal pytest fixtures, which only ever use the throwaway
  ``<POSTGRES_DB>_test`` database (refusing production, see
  ``tests/integration/conftest.py``); the development database is never touched.
* Before a mutation, the original file is copied to ``.mutation-backup/``. It is
  restored in ``finally`` after every mutant, its SHA-256 is verified, and the backup is
  removed. If a run is killed hard (no ``finally``), the next start restores any leftover
  backup before doing anything else.
* It refuses to run with ``APP_ENV=production``.
* Integration sessions are exclusive (lock file), so do not run other test sessions in
  parallel; they fail fast instead of interfering.

Exit status: 0 when every selected mutant is killed, 1 otherwise, 2 on a setup error.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

API = Path(__file__).resolve().parents[1]
BACKUP = API / ".mutation-backup"

TESTS = [
    "tests/integration/test_isolation.py",
    "tests/integration/test_repository_ownership.py",
    "tests/integration/test_auth.py",
    "tests/integration/test_budgets.py",
    "tests/integration/test_mcp_parity.py",
    "tests/integration/test_mcp_access.py",
    "tests/integration/test_documents.py",
    "tests/integration/test_extraction.py",
    "tests/unit/test_mcp.py",
    "tests/unit/test_auth_units.py",
]

DOCS = "src/nexus_api/documents/repository.py"
RAG = "src/nexus_api/rag/repository.py"
TOOLS = "src/nexus_api/agent/tools.py"
EXTRACT = "src/nexus_api/extraction.py"
AUTH_REPO = "src/nexus_api/auth/repository.py"


@dataclass(frozen=True)
class Mutant:
    id: str
    what: str
    path: str
    old: str
    new: str


MUTANTS = [
    Mutant(
        "M01",
        "get_document owner filter",
        DOCS,
        "select(Document).where(Document.id == document_id, Document.owner_id == owner_id)",
        "select(Document).where(Document.id == document_id)",
    ),
    Mutant(
        "M02",
        "dedup lookup owner filter",
        DOCS,
        "select(Document).where(Document.sha256 == sha256, Document.owner_id == owner_id)",
        "select(Document).where(Document.sha256 == sha256)",
    ),
    Mutant(
        "M03",
        "re-ingestion owner filter",
        DOCS,
        "            Document.id == document_id,\n            Document.owner_id == owner_id,\n"
        "            Document.status == from_status,",
        "            Document.id == document_id,\n            Document.status == from_status,",
    ),
    Mutant(
        "M04",
        "delete_document owner filter",
        DOCS,
        "            Document.id == document_id,\n            Document.owner_id == owner_id,\n"
        "            Document.status.not_in(ACTIVE_STATUSES),",
        "            Document.id == document_id,\n"
        "            Document.status.not_in(ACTIVE_STATUSES),",
    ),
    Mutant(
        "M05",
        "list_documents owner filter",
        DOCS,
        "        .where(Document.owner_id == owner_id)\n",
        "",
    ),
    Mutant(
        "M06",
        "vector search owner filter",
        DOCS,
        ".where(Document.embedding_model == embedding_model, Document.owner_id == owner_id)",
        ".where(Document.embedding_model == embedding_model)",
    ),
    Mutant(
        "M07",
        "ownership re-check under the budget lock",
        RAG,
        "        select(Conversation.id).where(\n"
        "            Conversation.id == conversation_id, Conversation.owner_id == owner_id\n"
        "        )",
        "        select(Conversation.id).where(Conversation.id == conversation_id)",
    ),
    Mutant(
        "M08",
        "get_conversation owner filter",
        RAG,
        "        select(Conversation).where(\n"
        "            Conversation.id == conversation_id, Conversation.owner_id == owner_id\n"
        "        )\n    )\n    return result.scalar_one_or_none()",
        "        select(Conversation).where(Conversation.id == conversation_id)\n    )\n"
        "    return result.scalar_one_or_none()",
    ),
    Mutant(
        "M09",
        "list_conversations owner filter",
        RAG,
        "        .where(Conversation.owner_id == owner_id)\n",
        "",
    ),
    Mutant(
        "M10",
        "delete_conversation owner filter",
        RAG,
        ".where(Conversation.id == conversation_id, Conversation.owner_id == owner_id)",
        ".where(Conversation.id == conversation_id)",
    ),
    Mutant(
        "M11",
        "per-user daily cap",
        RAG,
        "    if budget.user_id is not None and budget.user_daily_usd is not None:",
        "    if False:",
    ),
    Mutant(
        "M12",
        "agent list_documents owner filter",
        TOOLS,
        "Document.status == DocumentStatus.READY, Document.owner_id == owner_id",
        "Document.status == DocumentStatus.READY",
    ),
    Mutant(
        "M13",
        "agent read_pages owner filter",
        TOOLS,
        "Document.id == call.document_id, Document.owner_id == owner_id",
        "Document.id == call.document_id",
    ),
    Mutant(
        "M14",
        "extraction owner filter",
        EXTRACT,
        "Document.id == document_id, Document.owner_id == owner_id",
        "Document.id == document_id",
    ),
    Mutant(
        "M15",
        "CSRF check",
        "src/nexus_api/auth/session.py",
        "if request.method not in SAFE_METHODS and not tokens.csrf_matches(",
        "if False and not tokens.csrf_matches(",
    ),
    Mutant(
        "M16",
        "router-level default-deny guard",
        "src/nexus_api/api/v1/router.py",
        "protected = APIRouter(dependencies=[Depends(require_user)])",
        "protected = APIRouter()",
    ),
    Mutant(
        "M17",
        "MCP external server's fixed user",
        "src/nexus_api/mcp/server.py",
        '        if self.mode == "external":\n'
        "            assert self.user_id is not None  # noqa: S101 - external always has a user\n"
        "            return self.user_id\n",
        "",
    ),
    Mutant(
        "M18",
        "session revocation",
        AUTH_REPO,
        "                    UserSession.revoked_at.is_(None),\n"
        "                    UserSession.expires_at > now,\n"
        "                    UserSession.absolute_expires_at > now,\n"
        "                )\n            )\n        ).first()",
        "                    UserSession.expires_at > now,\n"
        "                    UserSession.absolute_expires_at > now,\n"
        "                )\n            )\n        ).first()",
    ),
    Mutant(
        "M19",
        "absolute session lifetime",
        AUTH_REPO,
        "                    UserSession.expires_at > now,\n"
        "                    UserSession.absolute_expires_at > now,\n"
        "                )\n            )\n        ).first()",
        "                    UserSession.expires_at > now,\n                )\n            )\n"
        "        ).first()",
    ),
]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _backup_path(rel: str) -> Path:
    return BACKUP / rel.replace("/", "__")


def restore_leftovers() -> None:
    """A previous run was killed hard: put every backed-up file back first."""
    if not BACKUP.is_dir():
        return
    for backup in BACKUP.iterdir():
        target = API / backup.name.replace("__", "/")
        shutil.copyfile(backup, target)
        print(f"restored {target.relative_to(API)} from an interrupted run", flush=True)
        backup.unlink()
    BACKUP.rmdir()


def run(mutant: Mutant) -> str:
    path = API / mutant.path
    original = path.read_bytes()
    text = original.decode()
    if text.count(mutant.old) != 1:
        return f"SETUP ERROR (pattern found {text.count(mutant.old)} times)"
    BACKUP.mkdir(exist_ok=True)
    backup = _backup_path(mutant.path)
    backup.write_bytes(original)
    try:
        path.write_text(text.replace(mutant.old, mutant.new))
        result = subprocess.run(  # noqa: S603 - our own interpreter and test suite
            [
                sys.executable,
                "-m",
                "pytest",
                "-x",
                "-q",
                "-p",
                "no:randomly",
                "-p",
                "no:cacheprovider",
                *TESTS,
            ],
            cwd=API,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
    finally:
        path.write_bytes(original)
        if _sha(path.read_bytes()) != _sha(original):  # pragma: no cover - must not happen
            raise SystemExit(f"FATAL: {mutant.path} was not restored; backup kept at {backup}")
        backup.unlink()
    if "Another test session is using the database" in result.stdout:
        return "SETUP ERROR (another test session holds the test database)"
    if result.returncode == 0:
        return "SURVIVED"
    failed = next((line for line in result.stdout.splitlines() if line.startswith("FAILED")), "")
    return f"KILLED {failed.removeprefix('FAILED ').split(' - ')[0]}"


def main(argv: list[str]) -> int:
    if os.environ.get("APP_ENV") == "production":
        print("refusing to run with APP_ENV=production", file=sys.stderr)
        return 2
    restore_leftovers()
    selected = [m for m in MUTANTS if not argv or m.id in argv]
    if not selected:
        print(f"unknown mutant ids: {argv}", file=sys.stderr)
        return 2
    outcomes: dict[str, str] = {}
    try:
        for mutant in selected:
            outcomes[mutant.id] = run(mutant)
            print(f"{mutant.id} {mutant.what}: {outcomes[mutant.id]}", flush=True)
    finally:
        if BACKUP.is_dir() and not any(BACKUP.iterdir()):
            BACKUP.rmdir()
    if any(o.startswith("SETUP ERROR") for o in outcomes.values()):
        return 2
    survived = [m for m, o in outcomes.items() if o == "SURVIVED"]
    print(f"{len(outcomes) - len(survived)}/{len(outcomes)} killed", flush=True)
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
