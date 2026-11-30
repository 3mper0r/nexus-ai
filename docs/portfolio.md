# NEXUS AI: technical case study

A document assistant that answers **only from your own PDFs, with page citations**,
built in seven milestones (M0–M6) as a production-quality portfolio project. Every
decision is recorded in an ADR, every milestone has a plan, an implementation report and
an independent audit.

## Problem

Language models answer fluently but without evidence. For documents a team depends on,
such as handbooks, contracts and policies, an answer is only useful if it can be checked.
The goal was an assistant that retrieves first, answers only from what it retrieved,
links every claim to a page and declines when the documents don't say. It also had to
stay safe to run for several users on one small host, with bounded cost.

## What it does

* Upload PDFs; they are split by page, embedded locally (multilingual, offline) and
  indexed in PostgreSQL with pgvector.
* **Search** with page references; **chat** in two modes:
  * **RAG mode:** one retrieval pass, then a streamed answer whose citations are validated
    against the passages actually sent.
  * **Agent mode:** a bounded LangGraph loop over three read-only tools, with a visible
    research trace.
* **Key facts:** structured extraction with page provenance.
* **Accounts**, with each user's documents, conversations and spend isolated.
* The library is also available to Claude Desktop and Claude Code as an **MCP server**.

## Architecture

```mermaid
flowchart LR
  B([Browser]) -- HTTPS --> C[Caddy]
  C --> W[Next.js 16<br/>Server Components, nonce CSP]
  W -- "Bearer + CSRF" --> A[FastAPI<br/>one process]
  A --> P[(PostgreSQL + pgvector)]
  A -. optional .-> L[(Claude API)]
```

Details: [architecture overview](architecture/overview.md) (diagrams of the request
flow, data model and answer sequence) and the [deployment guide](deployment.md).

## Key decisions and trade-offs

| Decision | Why | Cost accepted |
|---|---|---|
| Local embeddings (`multilingual-e5-small`, CPU) | No data leaves the host for search; free; offline | ~1.1 GB RAM, 2.2 GB API image |
| Claude's `search_result` blocks for citations, validated server-side | Citations point to real passages and pages; invalid ones are dropped | Tied to one provider's citation format |
| Explicit LangGraph `StateGraph` with hard limits (calls, tools, time, $) | Predictable cost and termination; inspectable trace | Less autonomy than an open agent |
| Server-side sessions, CSRF tokens, ownership in services **and** SQL | Revocable sessions; isolation that one missing check cannot break | More code than a JWT |
| Exactly one API process, enforced by an advisory lock | Slots, throttling and recovery stay correct without shared state | Vertical scaling only |
| Nonce CSP with dynamic rendering (Partial Prerendering off) | No inline script runs without a per-request nonce | Prerendered shells lost (TTFB still ~15 ms) |
| Compose on one host, Caddy as the only public container | One command to a working HTTPS stack; API and DB unreachable | No horizontal scaling or high availability |

All 39 decisions: [ADR index](decisions/README.md).

## Results

* **Retrieval** (synthetic bilingual set, 40 questions): hit@5 1.00, MRR 0.93, nDCG@10
  0.95, page accuracy 0.88; thresholds enforced in CI.
* **Answers** (paid evaluation, under a hard $0.50 cap): 15/15 answerable questions
  grounded with page-accurate citations (RAG and agent), 3/3 unanswerable questions
  declined, all prompt-injection probes resisted; RAGAS faithfulness 1.00.
* **Security** (M5 and M6 audits):
  * session, CSRF and ownership checks covered by 19 mutation tests, every one killed;
  * forged forwarding headers proven unable to dodge login throttling;
  * fail-closed production configuration;
  * no fixable HIGH/CRITICAL image findings;
  * no known vulnerable dependencies; no secrets in history.
* **Accessibility:** WCAG 2.2 AA rules via axe on every page (development and deployed
  stack), keyboard flows, 320 px reflow, text-spacing overrides; manual checks
  documented.
* **Operations:**
  * backup and restore drill with identical fingerprints of all user data, vectors
    included;
  * cold start to healthy in about 35 s;
  * graceful shutdown in about 3 s, recording interrupted answers as `cancelled`.

## Engineering practice

* Plan → approval → implementation → report → independent audit → commit, per milestone.
* Tests at four levels:
  * unit, about 300;
  * integration against a real PostgreSQL, about 185;
  * real-model tests;
  * browser tests: 22 scripted end-to-end and 8 against the deployed stack.
* CI with locked dependencies, pinned actions and images, and no paid calls.
* Cost control: every model call is reserved against global and per-user daily budgets
  before it is made; paid evaluation runs only on explicit opt-in.

## Limitations

The consolidated list is in the README (Known limitations). The main ones:

* single host and single API process;
* no MFA or email-based password reset;
* the API keeps general internet egress;
* no point-in-time recovery;
* evaluation uses a synthetic corpus.

## Further reading

* Milestone reports: [M1](milestones/m1-report.md) · [M2](milestones/m2-report.md) · [M3](milestones/m3-report.md) · [M4](milestones/m4-report.md) · [M5](milestones/m5-report.md) · [M6](milestones/m6-report.md)
* [CHANGELOG](../CHANGELOG.md)
