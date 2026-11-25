---
kind: spec
status: open            # open | done (when all its tickets are)
why:                    # the signs that made a spec needed
---

# NNN. What the work achieves, as a sentence

ADRs: `docs/adr/NNNN-....md`

## Problem

What is wrong or missing today, for whom.

## Decisions

What was decided, each with its ADR, and the decisions that got no ADR, each with its
reason in a line.

## The flow

The path through the services, in the order it runs: the request, the token, the question
to the monolith, the stored audio, the job, the model, the transaction, the retries.

## Behaviour

The cases across the flow, each with its answer: the main path and the refused ones (no or a
bad token `401`, someone else's resource `404`, a member without the permission `403`, an
empty or invalid parameter `422`, a conflict with the resource's state `409`, the monolith
not answering `503`, two requests at once, a message twice, late or out of order, the worker
killed in the middle of a job, an input the model cannot read).

## Seams

Where each case is tested, approved with the spec: each seam with what it catches and misses,
and the neighbouring tests it follows.

## Rollout

Existing data, a migration in steps, a flag. "None" when there is none.

## Not in this work

## Open questions

Each with the signal that would settle it.
