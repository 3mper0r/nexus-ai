# ADR 0034: Existing data goes to a bootstrap owner without credentials

* Status: Accepted (M5, 2026-11-29; D5, requirement A5)

## Decision
* Migration `0007`, when any document, conversation or ledger row exists:
  * it creates one user, `BOOTSTRAP_OWNER_EMAIL` (default `owner@localhost`, normalised),
    with `password_hash` NULL: it cannot sign in, and no default password exists;
  * it assigns every document and conversation to that user, and the ordinary ledger
    rows. Evaluation rows stay unowned;
  * it verifies, before enforcing anything, that the row counts of documents, chunks,
    conversations, messages, agent runs, steps and the ledger are unchanged and that no
    owned row lacks an owner. Any mismatch aborts the whole migration (transactional
    DDL);
  * it then enforces NOT NULL and the foreign keys, and replaces the global
    `uq_documents_sha256` by `uq_documents_owner_id_sha256`.
* An empty database gets no bootstrap user.
* `nexus-admin set-password --email owner@localhost` activates the account.
* The downgrade restores the 0006 schema with the data. It refuses when two owners
  store the same file, because global dedup could not be restored.

## Verification
* `test_migration_0007.py`: a scratch database at 0006 with every kind of row is
  upgraded. It checks:
  * the counts are equal;
  * there is one credential-less owner, with the email normalised from the setting;
  * evaluation spend is unowned;
  * NOT NULL and foreign-key violations are raised afterwards;
  * dedup is per owner;
  * the downgrade keeps the data;
  * an empty database gets no owner.
* Rehearsed on a copy of the dev database (spike S5): all rows kept.

## Consequences
* \+ No data loss and no credential to leak; existing installations keep working after
  one CLI command.
* − Until the password is set, pre-M5 data is reachable only through the CLI or SQL.
