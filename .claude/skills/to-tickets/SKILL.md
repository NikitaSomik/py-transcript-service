---
name: to-tickets
description: Cut a settled design in py-transcript-service into tickets - one per future pull request, each a complete slice with its cases, seams and blockers - for implement to build. Use when Nikita types /to-tickets, or says yes when another skill offers it; never on its own initiative. When the work is in another of the platform's repositories, it hands over to that repository's copy.
argument-hint: "[the spec's path, an ADR, a ticket to split, or nothing for the design just settled]"
---

# Cut the tickets

**Which repository.** A cloud session may hold several repositories (the monolith, Meet,
Transcript), each with a skill of this name, and only one of them loads. So first find the
repository the work is in: the one the arguments, the ticket or Nikita's request names;
otherwise the repository of the working directory (`git rev-parse --show-toplevel`);
otherwise the one directly under the working directory whose branch has changes against
`origin/main`. When none fits, or more than one, ask Nikita which. When that repository's
`.claude/skills/to-tickets/SKILL.md` is not this file (`${CLAUDE_SKILL_DIR}/SKILL.md`), this is
another project's copy: read that file and follow it instead, with the same arguments,
skipping its own "Which repository" paragraph; its `${CLAUDE_SKILL_DIR}` and relative links
mean that file's folder. Otherwise go on, with every command run in that repository (`cd`
there first) and every path under it.

What to cut: $ARGUMENTS, or the design settled in this conversation.

A ticket to split keeps its number for its first slice; the others are numbered after the
highest file, and a ticket that was blocked by it names the slice it needs.

A ticket is one future pull request: the plan `implement` builds from, starting at the
tests. This skill writes no code.

## 1. Read what it rests on

The spec when there is one, otherwise the conversation or the ticket to split; the ADRs it
names; [GLOSSARY.md](../../../GLOSSARY.md); the code of the packages involved, to see what
each slice touches. When the work shows a sign in [to-spec](../to-spec/SKILL.md) and no
spec holds its design, stop and ask whether to write the spec first, so that "yes" runs
`to-spec`.

## 2. Draft the slices

- A slice cuts a narrow but complete path: migration, domain rule, adapter, endpoint or
  worker, its
  tests and docs, and it fits one session with a fresh context. A slice per layer (the
  migration, then the endpoint) is not one: it cannot be tested on its own.
- A slice lives in one repository. Work that needs the monolith or Meet to change is a
  ticket for `php-workspace-service` or `go-meet-service`, which blocks the ticket here.
- A change that is easier after a refactor gets the refactor as its own ticket, first.
- A wide refactor goes expand, migrate, contract: the new form beside the old, the callers
  moved in batches, each blocked by the expand, and the old form removed in a ticket blocked
  by every batch.
- `Blocked by` names the tickets that must be merged first. None is the best case: tickets
  without blockers can be built at once.

## 3. Agree the cut

Before the cut is shown, a subagent with a fresh context, not a fork, reads each drafted
slice as `implement` will, with the spec when there is one, its ADRs and the code, and
lists what it would still have to ask. What the spec, an ADR or the code answers goes into
the slice. A minor call is made there and marked as Claude's call, with a one-line reason.
A question whose answer changes what gets built is shown with the cut, with its options
and a recommendation worded so that "yes" accepts it; one that needs an ADR goes back to
`grill-with-docs`. Nikita's answer is written into the slice, as his decision, and, when a spec
holds the design, into the spec as a case with its seam, before the tickets are written.

Show the slices as a numbered list, blockers first: the title, `Blocked by`, what it
delivers, and, when no spec holds them, each slice's cases and their seams. Say where you
would merge or split and which blocker you doubt, and why, so that "yes" accepts it;
Nikita confirms or corrects the size and the blockers. Show it again until he approves it.
This is the one approval of the tickets: their cases and seams come from the spec he
approved, or from this list.

## 4. Write them

- The folder of the spec, or `/mnt/project-files/tickets/` when it exists (a cloud
  thread), otherwise `.claude/tickets/`, which git ignores. A file `NNN-what-it-builds.md`,
  numbered after the highest file there in the order of the approved list, so that among
  the new tickets a blocker has the lower number, from
  [ticket-template.md](ticket-template.md), with `status: open`.
- Each ticket names its ADRs and its spec; the behaviour as cases, each with its answer,
  the allowed one and the refused one (`401`, `404`, `403`, `422`, `409`, `503`, a message twice, two requests at once);
  the seam of each case, from the spec when there is one; the packages, with any port,
  migration or index; the docs; what is not in it; the questions left open. Its size
  follows the change: a field with its validation takes five lines.
- In the domain's words, with packages and ports by name; no file paths and no code,
  which go stale: `implement` finds the files.
- A question left open on purpose is a ticket with `status: waiting` and the `signal:` that
  would make it needed; `implement` does not take it until Nikita opens it.
- Exactly one ticket carries the grill's patch (`grill-<topic>.patch`, all of the grill's
  edits): the first in the approved list that implements one of its ADRs, or the first
  ticket when the grill wrote none. Its Docs name the patch. The Docs of the last ticket
  that implements an ADR say that it turns the ADR `accepted`; when that is another ticket,
  it is blocked by the carrier.
- End with the list of files written and the questions left open, and ask whether to
  build the first ticket without blockers, so that "yes" runs `implement` with it. Nikita
  may still correct a ticket's file before it is taken; the file is the plan.
