# Production Incident Report: Partitioned Event Broker Replay & Consistency

On-call engineering escalated multiple data-integrity incidents across our partitioned, log-compacted event broker following a series of broker restarts, compactions, and consumer deployments. All normative invariants are specified in `docs/SPEC.md`.

## Reported Symptoms

1. **Corrupted tails and missing committed records after restart**: After unclean shutdowns, logs ending in a partially written frame fail on subsequent reads/appends, while logs with a flipped trailing checksum appear to lose the last valid record immediately preceding the corruption.
2. **Deleted keys reappearing after compaction**: Following background compaction and broker restart, entities that were explicitly deleted with tombstones reappear with stale pre-deletion values when consumers rebuild state from the compacted log.
3. **Silent duplicate and skipped messages during rolling consumer deploys**: When a single partition shifts from one consumer to another in a cooperative rebalance, commits from the previous owner or prior generation are occasionally accepted and overwrite the new owner's progress.
4. **Out-of-order and duplicate events from transactional outbox retries**: Under transient broker/DB failures, retrying a failed outbox message allows later messages for the same key to publish ahead of it, and crashes between broker publish and local acknowledgment result in duplicate records on the topic.
5. **Missing records when seeking inside sparse segments**: Reading from an offset that falls between sparse index entries skips over valid records instead of returning the exact batch starting at the requested offset.

## Verification

Run the baseline smoke test suite to verify basic produce/consume behavior:

```bash
pytest tests/test_smoke.py
```

Fix all root causes so the broker satisfies `docs/SPEC.md` under crash recovery, compaction, cooperative rebalance, outbox/DLQ retry, and segment-boundary stress tests. Do not modify `tests/test_smoke.py`.
