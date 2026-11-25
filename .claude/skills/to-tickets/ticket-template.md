---
status: draft           # draft | open (approved) | waiting | in-progress | done
signal:                 # for waiting: what would make it needed
spec:                   # the spec's file, if there is one
blocked-by:             # the tickets' files that must be merged first
branch:                 # set by implement when it creates the branch
pr:                     # set when the pull request opens
---

# NNN. What it builds, as a sentence

Repository: `py-transcript-service`

ADRs: `docs/adr/NNNN-....md`

## Behaviour

The cases, each with its answer: the main path and the refused ones that apply (no or a bad
token `401`, someone outside the workspace `404`, a member without the permission `403`, an
empty or invalid parameter `422`, a conflict with the resource's state `409`, the monolith
not answering `503`, a message twice, two requests at once).

- ...

## Seams

Where each case is tested: through the real entrypoint (the HTTP app or the worker), a
domain rule, an adapter against its fake.

## Modules

What changes in each package, with any port, migration or index.

## Docs

ADR status (`accepted` only with the last ticket that implements it), the README rule line,
the glossary.

## Not in this change

## Open questions

Each with the signal that would settle it.
