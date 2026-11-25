# py-transcript-service

![CI](https://github.com/NikitaSomik/py-transcript-service/actions/workflows/ci.yml/badge.svg)

Transcript: the speech-to-text service of a task tracker, a Python service beside the
Symfony monolith [symfony-todo-app](https://github.com/NikitaSomik/symfony-todo-app) and
the meetings service [go-meet-service](https://github.com/NikitaSomik/go-meet-service).

Like its neighbours, the project is about the decisions behind it: each one is written
down with the alternatives that lost and what the choice costs.

## Decisions

Transcript's own records are in [docs/adr](docs/adr/README.md):

| Question | Answer | Record |
|---|---|---|
| How is the code checked? | ruff, `mypy --strict`, a test that keeps the domain free of I/O, pytest and pip-audit, run on the host through uv, the same in `make verify` and CI | [0001](docs/adr/0001-the-code-is-checked-by-ruff-mypy-and-an-architecture-test-through-uv.md) |

The words are in the [glossary](GLOSSARY.md).

## What is here now

The rails only: the checks, CI and the setup for Claude Code. What Transcript does, and
how it talks to the monolith and Meet, is the next design.

## Running it

Python and its tools come from [uv](https://docs.astral.sh/uv/getting-started/installation/),
which installs the version in `.python-version` by itself.

```sh
uv sync --locked   # the virtual environment, from uv.lock
make verify        # everything CI runs
make help          # the other targets
```

## How a change is built

Design first, in rounds, then ADRs, tickets and one pull request per ticket:
[docs/workflow.md](docs/workflow.md). The rules for Claude Code are in
[CLAUDE.md](CLAUDE.md).
