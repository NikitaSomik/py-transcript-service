---
name: to-spec
description: Write the spec of a settled design in py-transcript-service - the decisions, the flow across packages and services, the seams to test at - for work that shows one of its signs, so that it outlives the grill session. Use when Nikita types /to-spec, or says yes when another skill offers it; never on its own initiative. When the work is in another of the platform's repositories, it hands over to that repository's copy.
argument-hint: "[what to spec, if not the design just settled]"
---

# Write the spec

**Which repository.** A cloud session may hold several repositories (the monolith, Meet,
Transcript), each with a skill of this name, and only one of them loads. So first find the
repository the work is in: the one the arguments, the ticket or Nikita's request names;
otherwise the repository of the working directory (`git rev-parse --show-toplevel`);
otherwise the one directly under the working directory whose branch has changes against
`origin/main`. When none fits, or more than one, ask Nikita which. When that repository's
`.claude/skills/to-spec/SKILL.md` is not this file (`${CLAUDE_SKILL_DIR}/SKILL.md`), this is
another project's copy: read that file and follow it instead, with the same arguments,
skipping its own "Which repository" paragraph; its `${CLAUDE_SKILL_DIR}` and relative links
mean that file's folder. Otherwise go on, with every command run in that repository (`cd`
there first) and every path under it.

What to spec: $ARGUMENTS, or the design settled in this conversation.

A spec is the synthesis of a settled design, not a new interview: what was decided, the flow
across the tickets and where it is tested. ADRs keep the decisions worth keeping; the spec
keeps the rest of what the tickets need and this session would otherwise take with it.
`to-tickets` cuts the work from it.

## 1. Is a spec needed

Go through the signs:

1. more than one ticket, with an order between them;
2. another service, or a change to the contract with the monolith or Meet;
3. an asynchronous flow or states: a webhook, a queue, retries, a state machine;
4. a rollout in steps: existing data migrated, a flag, a shadow mode;
5. three ADRs or more from this discussion.

One sign is enough. With none, say so in one line and ask whether to cut the tickets, so
that "yes" runs `to-tickets`: the ticket carries the design of a small change by itself.

## 2. Read what it rests on

The conversation, the ADRs it wrote or touched, [GLOSSARY.md](../../../GLOSSARY.md), and
the code of the packages involved. A decision the design left open is not settled here: it
goes back to `grill-with-docs`, or into the spec as an open question with the signal that
would settle it.

## 3. Choose the seams

A seam is where a behaviour is tested: through the real entrypoint (the HTTP app or the
worker), at a use case, at a domain rule, at an adapter against its fake (another service
as a fake HTTP server, the model behind its port). The existing ones
first, and the highest that can observe the behaviour; the fewer seams, the better: one
through HTTP at best, plus a unit test for each domain rule, as `project-review` asks. Name
the neighbouring tests each seam follows. They go into the spec's Seams, each case with its
seam and what it catches and misses, and Nikita approves them with the spec.

## 4. Write it

- The folder: `/mnt/project-files/tickets/` when it exists (a cloud thread), otherwise
  `.claude/tickets/`, which git ignores. A file `NNN-what-it-achieves.md`, numbered after the
  highest file there, from [spec-template.md](spec-template.md), `status: open`.
- In the domain's words. Packages, ports, messages and tables by name; no file paths and no
  code, which go stale before the last ticket is built. A snippet only when it states a
  decision more precisely than a sentence can, such as the shape of a payload.
- Before it is shown, a subagent with a fresh context, not a fork, reads the spec as the
  one who will cut and build its tickets, with the ADRs and the code, and lists what it
  would still have to ask. What the spec, an ADR or the code answers is written in. A minor
  call is made here and written in the spec as Claude's call, with a one-line reason. A
  question whose answer changes what gets built goes back to `grill-with-docs` when it
  needs an ADR; otherwise the spec is shown with the recommended answer already written in,
  marked as the recommendation, with the options beside it: "yes" accepts it with the spec,
  and another answer is written in as Nikita's decision and the spec shown again. Unlike a
  decision the grill left open on purpose (section 2), it is not left open with a signal.
- Show it, the seams first, and in the same message ask whether to cut the tickets:
  "yes" approves the spec and its seams and runs `to-tickets` with its path; "stop"
  approves only. A correction goes into the file, and the offer is made again.
