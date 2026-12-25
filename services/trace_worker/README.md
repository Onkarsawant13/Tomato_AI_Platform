# Trace worker

Planned for Phase 6. It will consume Redis Streams through an independent consumer group, persist idempotently, retry bounded failures, and dead-letter exhausted events. No worker behavior is claimed in Phase 1.
