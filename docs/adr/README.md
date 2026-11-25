# Architecture Decision Records

Each record captures one decision: the context that forced it, what was chosen, the
alternatives that lost and why, and what the choice costs.

The format is Michael Nygard's original ADR, extended with the "considered options" section
from [MADR](https://adr.github.io/madr/).

These are the decisions inside Transcript. A decision that changes the monolith or Meet, or
the contract between Transcript and either of them, is recorded in that service's
repository: [symfony-todo-app](https://github.com/NikitaSomik/symfony-todo-app/tree/main/docs/adr),
[go-meet-service](https://github.com/NikitaSomik/go-meet-service/tree/main/docs/adr).

A decision that was later revised is not deleted. It is marked as superseded and links to
the record that replaced it, so the history of how the design got here stays readable. A
decision withdrawn without a replacement is marked as deprecated.

Dates come from git history, and every record links the pull request that implemented it.
New records follow [the template](template.md), one decision each, and are written or
updated in the same pull request as the code. "Alternatives considered" lists only the
options that were really weighed. A new record gets a row in the table below.

A later change to a fact of an accepted record, which leaves its decision standing, is a
dated note in place: *Extended on 2026-12-01, in #12: …*. A changed decision is a new record
that supersedes the old one.

Statuses:

- **proposed** — written down, not implemented yet
- **accepted** — in force, matches the code
- **deprecated** — withdrawn, nothing replaced it
- **superseded** — replaced by the linked record

| # | Decision | Status | Date |
|---|---|---|---|
| [0001](0001-the-code-is-checked-by-ruff-mypy-and-an-architecture-test-through-uv.md) | The code is checked by ruff, `mypy --strict` and an architecture test, through uv, on the host and in CI alike | proposed | |
