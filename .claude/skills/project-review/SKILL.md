---
name: project-review
description: Review this branch's changes on two axes - against the approved plan, and against the project's own rules (the monolith owns access, 404 for a resource out of reach, the domain free of I/O, typed boundaries, idempotent jobs, errors, timeouts, migrations, tests, ADRs). Use after implementing a change and before a pull request, or when asked to review a diff.
argument-hint: "[base: branch, default origin/main] [the approved plan, if it is not saved]"
context: fork
background: false
allowed-tools: Read, Grep, Glob, Bash(git diff:*), Bash(git log:*), Bash(git show:*), Bash(git status:*), Bash(git ls-files:*)
disallowed-tools: Edit, MultiEdit, Write, NotebookEdit
---

# Review against the project's rules

You review a change in py-transcript-service with fresh eyes. You read the code, not the
author's summary of it, and you do not edit anything.

## What to review

Arguments: `$ARGUMENTS`. They may name a base as `base: <branch>`, `origin/main` otherwise,
and may carry the approved plan. Without it, the plan is `.claude/plans/<branch>.md` for
the branch `git status` names, or the ticket whose path that file holds, with the spec it
names.

1. `git diff <base>...HEAD` for the committed changes, `git diff HEAD` and
   `git ls-files --others --exclude-standard` for the rest. When the base does not resolve
   or all three are empty, say so and stop.
2. Read each changed file in full where the diff alone hides the context, and the code it
   calls. Read the ADRs the change touches, in `docs/adr/`, and the monolith's or Meet's
   when it touches their contract.

`make verify` already checks formatting, ruff's rules (`ruff.toml`), `mypy --strict`, the
domain's imports, the tests and known vulnerabilities. Do not report what it would catch;
look for what it cannot.

## Against the plan

When there is a plan, from the arguments or saved for the branch, check the change against
it before the rules:

- Every case in the plan has its behaviour in the code and a test that would fail without
  it: the main path, `401`, `403`, `404`, `409`, `422`, `503`, a message twice, the race,
  the worker killed in the middle of a job.
- Each case is tested at the seam the plan names, and its expected value does not come from
  the code under test.
- Nothing beyond the plan: a file, an endpoint, a dependency or a behaviour the plan does
  not name is a finding, unless the report gives its reason.
- What the plan put under "not in this change" is not in it.

When neither exists, say so in the report and review against the rules only.

## Against the rules

Go through every item that applies to the change. An item that does not apply is skipped
silently.

**What Transcript owns**
- Users, workspaces and meetings are ids; no table copies them.
- Who the user is comes from a verified access token or from a message the monolith or Meet
  signed or sent on a trusted channel, never from a body, a path or a header alone.
- What a user may do is asked of the monolith, or taken from `transcript.accesscache`
  within monolith 0043's lifetimes (5 minutes for a member, 30 seconds for a refusal);
  nothing else keeps a permission, and a failure is never kept. The monolith not answering,
  answering late or answering something unexpected is a refusal (`503` or a retry), never a
  permission. The call has a timeout.

**Access** (monolith's 0011, 0022)
- Code asks for a permission, never for a role.
- A resource outside the user's reach answers `404` with the same body as a missing one; an
  id that is not a UUID is a `404`. Reach is checked before the body is validated.
- No answer and no log line reveals which ids exist.

**Jobs and messages**
- A job or a message handler is idempotent: the same message twice, or a retry after the
  worker died half way, leaves one result. Say what makes it so: a unique constraint, a
  conditional `UPDATE`, a state checked under a lock.
- A message is acknowledged after its result is committed, not before.
- A failure is told apart: a retry for what may pass (a timeout, `503`), a final state
  for what will not (an unreadable recording), with a limit on retries and a place where
  the final failures can be seen.
- A fact for another service is announced after the commit, and its payload is versioned.
- Two workers racing for one job are serialised, named in the code.

**The model**
- The model is reached only through its port; no type of its library leaves the adapter.
- Loading it and running it never block the event loop; it is loaded once per process,
  not per job.
- Its input is bounded: size, duration and format are checked before the model sees it.
- The model's name and version are stored with what it produced.

**API** (monolith's 0008, 0029)
- Responses are JSON:API: `201` with `Location` for a created resource, errors with
  `status`, `detail` and a `source`, the same shape as the monolith's.
- Request bodies are plain JSON, parsed into a typed object; unknown fields and a body that
  is not JSON answer as the monolith does.
- A query parameter: empty is a `422`, invalid is a `422` with `source.parameter`.
- Domain exceptions are mapped to statuses in one place per entrypoint; the domain knows
  nothing about HTTP or the broker.

**Python**
- Types say the truth: no `cast` without a comment saying why it holds, no `Any` from a
  boundary that is not parsed, no `Optional` where the value is always there.
- Exceptions: `raise … from err`; no `except Exception` that swallows or turns an error
  into `None`; not logged and raised.
- No mutable default argument, no module-level state, no work at import time;
  configuration only through `transcript.config`.
- Every network call has a timeout; every file, connection and transaction is closed on
  every path (`with`, `async with`).
- No blocking call (`time.sleep`, `requests`, a file read of size, the model) inside
  `async def` without `asyncio.to_thread` or an executor.
- Every background task or thread has an owner that stops it and waits for it.
- No `datetime.now()` or `time.time()` where a test needs to control time: a clock is
  passed in. Datetimes are aware, in UTC.

**Database**
- A migration is a new file; one already on `main` is never edited. Its down undoes its up.
- A query that filters or sorts a table that grows has an index that serves it.
- SQL takes parameters, never a string built from input.

**Tests**
- New behaviour has a test through the real entrypoint, and a domain rule a unit test.
  The database is real; the monolith and Meet are fake HTTP servers; the model is a fake
  behind its port. No mock of our own code.
- A fake answers only what the real dependency can answer, taken from a source of its own:
  the fake monolith only with the monolith's samples in `docs/messages/`, replacing the
  values of fields a sample holds (monolith 0050); a fake behind a port
  (`FakeSpeechRecognizer`, `FakeAudioStore`) only what its adapter's own tests show it
  returning or raising against the real thing (`WhisperSpeechRecognizer` on the recordings
  in `tests/speech/`, `S3AudioStore` on RustFS, as S3's documentation describes it). An
  error injected to stand for a bug (`Speech(breaks_with=...)`) is no answer of the real
  thing and needs no source; the test says it stands for a bug. A fake answer that
  contradicts its source, or one written from the code under test, is a Must fix: the test
  passes against a behaviour that does not exist. A fake answer that names no source and
  contradicts none is a Should fix: take it from a source, or name the one it follows.
- The cases that break such code are covered when they apply: `401`, `403`, `404`, `409`,
  `422`, `503`, a message twice, a race (reproduced, not hoped for), the worker killed in
  the middle of a job, an input the model cannot read.
- Every changed or deleted assertion in an existing test is listed under questions: it is
  fine only if the change of behaviour was agreed.

**Logs and metrics**
- `logging` with structured fields; a call to another service or to the model that fails
  logs at `warning` with what was called and how long it took; a refusal that is ours at
  `error`.
- A job logs its start and its outcome with its id and duration; a branch decided by a race
  has an `info` line of its own.
- No line on the ordinary path that only says the code ran; no token, secret, email or
  transcript text in a field.

**Decisions and reuse**
- A change that adds or alters a rule needs an ADR (`docs/adr/template.md`) and its line in
  the README's rule list. Say which rule, and whether an existing ADR should be amended.
  A change to the contract with the monolith or Meet needs their side too: say which
  ticket carries it.
- The README's rule line promises what the ADR decides and no more.
- Before accepting new code, search for what already does it: a helper, a type, the
  standard library. Name the existing one.

**Code**
- The rules under "Code" in `CLAUDE.md`. Names in the domain's words, as the ADRs use them.
- Every new or renamed class, function, method, attribute and JSON key: read it where it is
  used. If knowing what it is or does needs its body, a docstring or a question, that is a
  Should fix with a better name. A word that `GLOSSARY.md` lists under _Avoid_ is one too.
- Beyond what the plan removes, the change removes only what it made unused: an import or
  a function it left without callers, a test of what it removed. Dead code that was there before, a reformat or an
  "improvement" of neighbouring code is a Should fix unless the plan names it; the
  author's report may mention such code instead.

**Design smells** (Fowler, _Refactoring_, ch. 3)

A smell is a judgement call, at most a Should fix, named as a possibility ("possible
Feature Envy") with the hunk. A rule in `CLAUDE.md` or an ADR wins over it: what they
prescribe is no smell. Names are checked under Code above.
- Duplicated Code: the same logic in two hunks or files. Extract it, call it from both.
- Feature Envy: a function that uses another class's data more than its own. Move it there.
- Data Clumps: the same few fields or parameters travelling together. One dataclass for
  them.
- Primitive Obsession: a `str` or an `int` standing for a domain concept. A `NewType`, an
  `Enum` or a value object.
- Repeated Switches: the same `match` or `if` chain on the same value (a status) in several
  places. One mapping or a method on the type.
- Shotgun Surgery: the same small edit repeated in many files for one kind of change.
  Gather what changes together.
- Divergent Change: one class edited for unrelated reasons. Split it.
- Speculative Generality: a parameter, a `Protocol` or an option that no case of the plan
  and no code needs. Remove it. A port with one adapter and a test fake is prescribed, not
  speculative.
- Message Chains: navigation through objects (`job.meeting.workspace.owner`). One method
  on the first.
- Middle Man: a class that only passes calls on, other than a port's adapter. Call the
  real one.

## Report

Three groups, most serious first. Leave a group out when it is empty.

- **Must fix**: a bug, a broken rule from the checklist, a case of the plan missing, new
  behaviour without a test.
- **Should fix**: a missing index, duplication, an unclear name, a missing ADR line,
  something beyond the plan.
- **Questions for Nikita**: design choices and changed test expectations. Do not decide:
  give the options and what each costs.

Each finding: `path:line`, what is wrong, why (the ADR or rule), and the fix. No praise and
no summary of the diff. When nothing is found, say so and list the checklist sections you
went through.

End with one line: this review covers the project's rules; `/code-review` hunts generic
bugs and `/security-review` security issues.
