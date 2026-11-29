# ADR 0026: An MCP server over stdio, as a thin adapter over the agent's tools

* Status: Accepted (M4, 2026-11-29)

## Context
NEXUS's document library should be usable from MCP clients (Claude Desktop, Claude
Code) without a second implementation of search, listing and page reading. M4's
approved decisions: stdio only, FastMCP 4, no duplicated business logic, read-only.

## Decision
* **`nexus-mcp`** (`python -m nexus_api.mcp`) runs a FastMCP 4.2.6 server on **stdio**
  (`run_stdio_async`). stdout carries JSON-RPC; logs go to stderr. There is **no network
  listener**: MCP over HTTP waits for authentication (M5) and a deployment story.
* **Capabilities** (all `readOnlyHint: true`, `destructiveHint: false`,
  `openWorldHint: false`):
  * tools `search_documents`, `list_documents`, `read_pages`, with the agent's tool
    descriptions;
  * resources `nexus://documents` (JSON list) and the template
    `nexus://documents/{document_id}/pages/{page}` (plain text of one page).
* **No business logic in the adapter.** Every call goes through the agent's
  `parse_input` (Pydantic models, bounds, `extra="forbid"`) and the same
  `DatabaseToolExecutor` (`SELECT`s plus a local embedding), with the per-call result cap
  `MCP_MAX_RESULT_CHARS`. FastMCP runs with `strict_input_validation=True` and
  `mask_error_details=True`: unexpected exceptions never reach the client.
* **Results are structured JSON** (`McpEvidence`, `McpListing`): document id, source URI,
  chunk id, page, text. MCP has no `search_result` content type (spike S3); our own client
  rebuilds those blocks (ADR 0027). Other clients see readable JSON with pages.
* **Settings come from the environment** (`uv run --env-file .env nexus-mcp`). The server
  needs the database and the embedding model; it never needs or reads an Anthropic key.
  The model is loaded before serving, so the first search never meets a loading model.

## Consequences
* \+ One implementation of each capability; the MCP path cannot drift from the agent's
  validation or limits (parity tests, ADR 0027).
* \+ A local process the user starts: the trust boundary is the user's own account, as
  for the API on loopback.
* − Read-only is enforced in code (only `SELECT`s), not by the database: the server uses
  the application's database role. A read-only role for MCP is an M5/M6 item.
* − Document text returned by tools is untrusted; the server's instructions say so, but
  injection resistance in a third-party client depends on that client.
* − Each client starts its own server process with its own copy of the model (~1 GB RAM).
