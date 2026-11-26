# 0008. The HTTP API is served by FastAPI on uvicorn

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Transcript answers two endpoints: the hand-over from Meet and the reading of a transcript
([0002](0002-transcript-transcribes-the-recordings-meet-hands-over.md),
[0007](0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md)), plus health
and metrics. The rules ask for typed objects at the edge and `mypy --strict`
([0001](0001-the-code-is-checked-by-ruff-mypy-and-an-architecture-test-through-uv.md)).
The standard library has no HTTP framework fit for a service.

## Decision

- **The API is a FastAPI application served by uvicorn.** Request bodies are parsed into
  typed models at the edge, once; the domain never sees a `dict`.
- **The responses follow the monolith's API**: JSON:API documents, plain JSON bodies, the
  same error format (monolith 0008, 0034).

## Alternatives considered

- **Django with Django REST Framework.** An ORM, an admin and migrations come with it, for
  a service of two endpoints whose rules ask for a domain free of the framework.
- **Flask or Starlette alone.** Smaller, but parsing into typed models and the OpenAPI
  document would be written by hand.

## Consequences

- Two dependencies, FastAPI and uvicorn, with Pydantic under FastAPI.
- The OpenAPI document comes from the code.
- Revisit if the API grows into many resources with an admin, where Django pays for itself.
