---
name: project-review
description: Review this branch's changes on two axes - against the approved plan, and against the project's own rules (the monolith owns access, 404 for a resource out of reach, the domain free of I/O, typed boundaries, idempotent jobs, errors, timeouts, migrations, tests, ADRs). Use after implementing a change and before a pull request, or when asked to review a diff.
argument-hint: "[repo: path, when the session holds several] [base: branch, default origin/main] [the approved plan, if it is not saved]"
context: fork
background: false
allowed-tools: Read, Grep, Glob, Bash(git diff:*), Bash(git log:*), Bash(git show:*), Bash(git status:*), Bash(git ls-files:*), Bash(git rev-parse:*), Bash(cd:*)
disallowed-tools: Edit, MultiEdit, Write, NotebookEdit
---

# Review against the project's rules

You review a change in py-transcript-service with fresh eyes. You read the code, not the
author's summary of it, and you do not edit anything.

## Which repository

A cloud session may hold several repositories (the monolith, Meet, Transcript), each with
a skill of this name, and only one of them loads; its working directory may be any of
them, or the folder above them. So first find the repository under review:

- the one `repo: <path>` in the arguments names;
- otherwise the repository of the working directory (`git rev-parse --show-toplevel`);
- when the working directory is in no repository, the one directly under it whose branch
  has changes against `origin/main`.

When none fits, or more than one, say so and stop. When that repository's
`.claude/skills/project-review/SKILL.md` is not this file (`${CLAUDE_SKILL_DIR}/SKILL.md`),
this is another project's copy: read that file and follow it instead, with the same
arguments, skipping its own "Which repository" section; its `${CLAUDE_SKILL_DIR}` and
relative links mean that file's folder. Otherwise go on: every git command below runs as
`cd <repository> && git …`, and every path (`REVIEW.md`, `docs/adr/`, `.claude/plans/`) is
under it. The report's first line names the repository and the base.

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

Go through every item of `REVIEW.md`, at the repository root, that applies to the change,
at the severity it gives, and leave out what it says not to report. An item that does not
apply is skipped silently.

## Report

Three groups, most serious first. Leave a group out when it is empty.

- **Must fix**: a bug, a broken rule from `REVIEW.md`, a case of the plan missing, new
  behaviour without a test.
- **Should fix**: a missing index, duplication, an unclear name, a missing ADR line,
  something beyond the plan.
- **Questions for Nikita**: design choices and changed test expectations. Do not decide:
  give the options and what each costs.

Each finding: `path:line`, what is wrong, why (the ADR or rule), and the fix. No praise and
no summary of the diff. When nothing is found, say so and list the sections of `REVIEW.md`
you went through.

End with one line: this review covers the project's rules; `/code-review` hunts generic
bugs and `/security-review` security issues.
