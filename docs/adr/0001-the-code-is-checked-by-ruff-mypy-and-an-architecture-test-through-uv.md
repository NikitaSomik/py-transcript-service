# 0001. The code is checked by ruff, mypy --strict and an architecture test, through uv

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Transcript is the third service of the task tracker and the first in Python. Its
neighbours hold their code to strict, automatic checks that Claude Code runs before it
finishes and CI runs on every pull request: PHPStan at level 10 and Deptrac in the
monolith, golangci-lint and the race detector in Meet. Python checks nothing by itself:
types are optional, and any module may import any other. Without the same floor here, the
rules in `CLAUDE.md` would be held by review alone.

The service will run a speech model, whose libraries ship native wheels for macOS and
Linux, so it must run where Nikita develops as well as in CI.

## Decision

- **uv** installs Python at the version of `.python-version` and the dependencies locked
  in `uv.lock`, pinned to exact versions. Every check runs through `uv run --locked`, on
  the host as in CI; Docker is for what the service talks to, not for the checks.
- **ruff** formats the code and lints it with a wide set of rules (`ruff.toml`), including
  bugbear, bandit, pylint's and the rules against boolean flags and relative imports.
- **mypy --strict** types every module and test (`mypy.ini`), with explicit `Any`
  forbidden.
- **An architecture test** (`tests/test_architecture.py`) keeps `transcript.domain` free
  of anything but itself and the standard library without its I/O.
- **pytest** runs the tests (`pytest.ini`) with warnings as errors and strict markers.
- **pip-audit** checks the locked dependencies for known vulnerabilities.
- `make verify` runs all of them and is what CI runs; `bin/verify-fast` runs them over
  what a branch changed and refuses a new `noqa`, `type: ignore` or skipped test. The
  configs, the architecture test, the Makefile, `bin/verify-fast` and CI are denied to
  Claude's edits.

## Alternatives considered

- **pyright instead of mypy.** Faster and stricter on inference. Lost because mypy is the
  reference the libraries' stubs are written against and its plugins (pydantic) are
  maintained; the speed does not matter at this size. Revisit when `make typecheck` takes
  longer than the tests.
- **import-linter instead of the architecture test.** The tool Deptrac would map to. Lost
  because it refuses a contract over a package that does not exist yet and cannot refuse
  the standard library's I/O; the test covers the one rule there is in forty lines. Revisit
  when a second rule between packages appears (adapters must not import entrypoints).
- **Everything in Docker, as in the monolith.** One environment for everyone. Lost because
  the host's Python is not too old here: uv brings the exact version, and a container in
  every check would slow each edit's hook for nothing.
- **Poetry or pip-tools instead of uv.** Both lock dependencies. Lost because uv also
  installs Python itself and is an order of magnitude faster, which matters in a hook that
  runs on every edit.

## Consequences

- One tool, uv, is a prerequisite on the host, as Go is for Meet.
- A dependency without type information needs stubs or a typed wrapper at its adapter,
  since explicit `Any` is refused; the speech model's library is the likely first.
- Loosening a check is a change to a denied file, made by Nikita in a pull request of its
  own, never inside a feature.
