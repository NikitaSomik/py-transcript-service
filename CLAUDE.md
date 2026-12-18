# py-transcript-service

Transcript: the speech-to-text service of the team workspace platform, a Python service
beside the Symfony monolith
[php-workspace-service](https://github.com/NikitaSomik/php-workspace-service) and the Go
service [go-meet-service](https://github.com/NikitaSomik/go-meet-service). The point of the
project is the decisions: each one is an ADR in `docs/adr/` (template and rules:
`docs/adr/README.md`), and the README links every rule to its ADR. Decisions that change the
monolith or Meet are recorded in their repositories; decisions inside Transcript are
recorded here.

## How we work

- Nikita sets the direction. System design and architecture are decided together, in
  discussion, before code, with the `grill-with-docs` skill: questions in rounds, then the
  ADRs. Then `/to-spec` for work that shows one of its signs and `/to-tickets` to cut the
  work into tickets: each step ends by offering the next, and Nikita's "yes" runs it.
  Claude writes the code. The whole flow: [docs/workflow.md](docs/workflow.md).
- Answer the question asked; do not jump to plans, pull requests or side topics.
- Open questions are settled before coding, not guessed. Where there is a choice, Claude
  lays out the options with their cost and recommends one. "Not needed now" is a valid
  answer when it names the signal that would make it needed.
- A change that involves decisions is built with the `implement` skill: an approved ticket
  or one plan with its questions and approaches, tests first, code, verify, reviews,
  report. A typo, a rename or a comment is made directly.
- A decision worth keeping gets an ADR: Context / Decision / Alternatives considered /
  Consequences, updated in the same pull request as the code.
- Everything in the repository is in English: code, comments, ADRs, commits, pull requests.
- One task, one branch from `main`, named `feature|fix|refactor|chore/<area>-<what>`;
  never commit to `main`, never rewrite a pushed branch. A generated name such as
  `claude/project-thread-4f7r99` is never used: a cloud session that starts on one
  switches to a named branch from `main` before its first commit, and never pushes it.
- Commit locally as the work goes; push or open a pull request only when Nikita says so;
  Nikita merges. A commit not yet pushed may be amended.
- Commits follow [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/):
  one line, `type(area): lowercase imperative summary`, no period, no body, no trailers.
  The type is one of `feat`, `fix`, `refactor`, `test`, `docs`, `ci`, `chore`; a change
  that breaks a contract (an API, a message, a schema) is marked with `!` before the colon
  (`feat(api)!: …`). A pull request's title is its commit line. Author
  `Mykyta <nikitasomusev@gmail.com>` (Nikita), unsigned
  (`git -c commit.gpgsign=false commit`). The area is a package or `docs`, `ci`, `claude`.
- Pull requests are described with the `pr` skill: no Claude attribution or "Generated
  with" line; do not assign Nikita or request his review.
- After a task that went harder than it should have, Nikita may run `/retro`: it proposes
  changes to the checks, skills and rules, and changes nothing by itself.

## Commands

Python runs on the host through [uv](https://docs.astral.sh/uv/), at the version
`.python-version` names; uv fetches it and installs the locked dependencies
(`uv sync --locked`). `make help` lists the targets.

- `make verify-fast`: what the branch changed: ruff (lint and format), mypy, the tests, no
  new `noqa`, `type: ignore` or skipped test, no edited migration from `main`. The Stop
  hook runs it.
- `make verify`: everything CI runs, with `pip-audit`. Work is done when this is green.
- `make fmt`: format the code and sort the imports.
- One test: `uv run pytest tests/test_something.py::test_name`
- Secrets go to `.env.local`, never to a tracked file.

## Done means

- `make verify` is green, and the report shows the commands and their output, not
  "tests pass".
- Every behaviour has an allowed case and a refused one, each with its test; coverage does
  not mean the cases are covered.
- A failing check is fixed in the code. Checks are never loosened: no edits to their
  configs (`ruff.toml`, `mypy.ini`, `pytest.ini`), no `# noqa`, no
  `# type: ignore`, no `pytest.skip` or `xfail`, no test expectation changed to fit the
  code unless the change of behaviour was agreed.
- Before a change is shown for a pull request, the `project-review`, `code-review` and
  `security-review` skills have gone through it, and each finding is fixed or answered.
  They run from this repository's directory (`cd` there first), and `project-review` gets
  `repo: <its path>`: a cloud session may hold several repositories and start above them,
  and each review reads the diff of the working directory.

## Rules the code does not show at a glance

- Transcript owns transcripts only. Who a user is and what they may do in a workspace
  belong to the monolith; Transcript refers to users, workspaces and meetings by id and
  keeps no copy of them in its database. It keeps a member's access in memory for up to 5
  minutes and, once signals are built, forgets it on the monolith's signal
  ([0012](docs/adr/0012-transcript-keeps-a-members-access-in-memory-and-forgets-it-on-a-signal.md)).
- Audio comes only from Meet, handed over on `POST /internal/v1/recordings` with a service
  token, once per meeting; the same meeting again changes nothing
  ([0002](docs/adr/0002-transcript-transcribes-the-recordings-meet-hands-over.md)).
- A meeting has at most one transcript; a phrase keeps the user id of the track it came
  from; v1 has no way to delete a transcript, and a request to delete one is carried out
  by hand
  ([0003](docs/adr/0003-a-transcript-belongs-to-its-meeting.md)).
- A transcription changes status only through its transitions; the phrases and `done` are
  written in one transaction
  ([0005](docs/adr/0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md)).
- A track's audio is deleted once its transcription is `done` or `failed`
  ([0006](docs/adr/0006-audio-is-read-through-audiostore-and-deleted-once-the-job-is-final.md)).
- A transcript outside the user's reach answers `404`; when the monolith does not answer,
  `503` ([0007](docs/adr/0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md)).

## Code

- The standard library first (`asyncio`, `logging`, `dataclasses`, `enum`, `pathlib`),
  a dependency only for what it cannot do well. A new dependency is agreed with Nikita
  before `uv add`; dependencies are locked in `uv.lock` and pinned to exact versions.
- Layout: `src/transcript/<package>`, one package per concern. `transcript.domain` holds
  the rules and the ports, and imports only itself and the standard library without its
  I/O; adapters import the domain. `tests/test_architecture.py` enforces it.
- Fully typed: `mypy --strict` passes without `Any` leaking from a boundary. A value from
  outside (a request, a message, the environment) is parsed into a typed object at the
  edge, once; the domain never sees a `dict` of unknown shape.
- Errors: a refusal the API or the worker answers is an exception in the domain named
  after the refusal, with PEP 8's `Error` suffix (`TranscriptNotFoundError`), mapped to a
  status or an outcome in one place per entrypoint. `raise … from err` keeps the cause; no bare `except:`, no
  `except Exception` that swallows. Errors are raised, not logged and raised.
- Every call over the network has a timeout. Blocking work (the model, the disk) does not
  run on the event loop.
- No global state: no module-level variables other than constants, the logger and a
  `ContextVar` that carries a request's log context (`REQUEST_ID`), no work at import
  time. Configuration comes from the environment once, in `transcript.config`, and is
  passed down; nothing else reads `os.environ`.
- Time comes from a clock that is passed in where a test needs to control it; nothing
  sleeps in a test.
- A background task or a thread has an owner who stops it and waits for it.
- Meaning on the surface: a condition that decides behaviour is a plain `if`; keyword-only
  arguments (`*`) where neighbouring parameters share a type; no bare `None`, `""` or `0`
  argument that carries a meaning; a `bool` parameter that changes behaviour becomes two
  functions or an `Enum`.
- A comment only for a reason the code cannot show; none that restate a name or a body,
  and none in Docker or compose files. A docstring only when the name does not say it all.
- A name reads at its call site without opening the body, in the domain's words
  ([GLOSSARY.md](GLOSSARY.md)) and in Python's (PEP 8): no type suffix such as `Impl`,
  `Service`, `Manager` or `Interface`; a port is a `Protocol` named after its role
  (`SpeechRecognizer`), its adapter after what it talks to (`WhisperSpeechRecognizer`). A
  function is named for all it does or returns; when no honest name fits, the design is
  wrong, not the name. `find_…` may return `None`, `get_…` raises. A test is named for the
  behaviour it pins (`test_transcript_of_an_unknown_meeting_answers_404`).
- Tests: pytest, plain functions and fixtures, `pytest.mark.parametrize` where cases differ
  by data. The I/O through the real entrypoint; other services replaced by fake HTTP
  servers, a model by a fake behind its port, a database real. No mocks of our own code.
- Non-ASCII test data is Latin with diacritics (`MÜLLER@example.com`).

## Dead end

A dead end is a fact, not a mood: the same symptom reported again after its fix, the same
place edited a third time or an own change reverted, three failed attempts at one problem,
replies growing shorter and sharper, or "stop, meta-position" from Nikita. Sharpness means
the approach is wrong and information is being lost, not a reason to apologise. Stop
editing and follow the `dead-end` skill.

## Rails

In `.claude/settings.json`:

- Deny rules keep the check configs, `tests/test_architecture.py`, CI, the Makefile and
  `bin/verify-fast` unedited, and refuse commands that throw away work or data, such as
  `docker compose down -v`. `git push`, opening a pull request, `uv add`, `uv remove` and `uv lock --upgrade` ask
  first.
- After each edit of a Python file a hook runs `ruff format` on it and sorts its imports.
- Before Claude finishes, a hook runs `bin/verify-fast`; while it fails, Claude keeps
  working.

The rails are changed by Nikita.
