# 0009. Transcript exposes Prometheus metrics and writes JSON logs, for the observability stack to collect

- Status: accepted
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

The services are to start together with one command, with an observability stack beside
them (Prometheus, Loki and Grafana) under a Compose profile of its own; that stack does not
exist yet, and neither Meet nor the monolith exposes metrics today. Transcript runs two
processes, the API and the worker
([0005](0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md)), and the
worker is where the time goes.

## Decision

- **Metrics are pulled, not pushed**: the API serves `/metrics` in Prometheus' format, and
  the worker serves its own on a port of its own, since it is a process of its own. Among
  them: transcriptions by final status, time from hand-over to `done`, recognition time
  per minute of audio, transcriptions waiting in `queued`.
- **Logs are JSON lines on standard output**, one per event, with the request's
  `X-Request-Id` or the transcription's id; a log collector reads them from Docker.
- **`/health` says the process is up; `/ready` also checks PostgreSQL and the S3 storage.** Neither
  is routed by nginx from outside.
- Transcript knows nothing of the stack: when the stack arrives, it only adds the scrape
  targets.

## Alternatives considered

- **Pushing to a gateway or a collector.** It suits short jobs that end before a scrape;
  both processes of Transcript run all the time.
- **OpenTelemetry for metrics and traces from the start.** One standard across the three
  services and traces through a hand-over, but a collector to run and an SDK in each
  service, before any of them has a metric.

## Consequences

- `prometheus-client` is a dependency; the worker opens a second port.
- Revisit with OpenTelemetry when a request has to be followed across the monolith, Meet
  and Transcript.
