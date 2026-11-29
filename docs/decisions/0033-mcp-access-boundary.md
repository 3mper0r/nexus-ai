# ADR 0033: MCP access boundary: one user per external server, owner per call when delegated

* Status: Accepted (M5, 2026-11-29; D7, requirement A3: the trusted-local-operator model)

## Decision
* **External stdio clients** (Claude Desktop, Claude Code): the server acts as exactly
  one user, `NEXUS_MCP_USER`, resolved before anything is served. A missing, malformed
  or unknown user makes the process exit with status 2, before the embedding model loads
  and before a byte is written to stdout. Request metadata from the client cannot change
  the user.
* **API-managed execution** (`AGENT_TOOL_BACKEND=mcp`):
  * The API starts its child with `NEXUS_MCP_MODE=delegated`, and sends the run's owner
    (from the validated session) in the MCP request `_meta` (`nexus/owner`).
  * The model cannot set it: `_meta` is not a tool argument, the published schemas (and
    their pinned hashes) are unchanged, and unknown arguments are rejected.
  * A delegated call without a valid owner is refused before any work; resources are not
    served in this mode.
  * The parent's `NEXUS_MCP_USER` never reaches the child.
* **Documented boundary:** the stdio server reads PostgreSQL with the application's
  credentials. Whoever can start it can read the database directly. Per-user scoping in
  MCP keeps each user's client to their own documents; it is **not** a boundary against
  the local operator. A boundary for remote clients needs MCP over HTTP with OAuth,
  which M5 does not introduce.

## Verification
* Unit:
  * delegated calls without an owner, with a malformed one, or with an `owner_id`
    argument are refused;
  * the owner is taken only from metadata;
  * an external server ignores metadata;
  * the API client sends the run's owner;
  * the child gets delegated mode and no `NEXUS_MCP_USER`.
* Integration:
  * the real `python -m nexus_api.mcp` exits 2 for a missing, invalid or unknown user,
    with nothing written to stdout;
  * a valid user resolves case-insensitively;
  * user B's agent on the MCP backend cannot list, search or read user A's document.

## Consequences
* \+ Claude Desktop can be pointed at one person's library without seeing anyone else's.
* − One server per external user; local operators remain trusted (as before).
