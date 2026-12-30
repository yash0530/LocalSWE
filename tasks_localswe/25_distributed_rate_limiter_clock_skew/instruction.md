# Task: Hierarchical Distributed Rate Limiter with Clock-Skew Safety

## Objective
Fix and harden the multi-file Python rate-limiting library in `ratelimit/` to guarantee monotonic clock-skew and NTP backward-jump safety, atomic thundering-herd admission, exact/bounded sliding-window limiting, conservation-preserving hierarchical quota borrowing, and partition-resilient distributed rate limiting with rapid convergence on heal.

Pure Python >= 3.11 standard library only (`pytest` for tests).

## Repository Layout
- `ratelimit/__init__.py` — public exports
- `ratelimit/clock.py` — `Clock` protocol, `SystemClock`, `FakeClock`, `MonotonicGuard`
- `ratelimit/bucket.py` — `Decision` and thread-safe `TokenBucket`
- `ratelimit/sliding.py` — `SlidingWindowLog` (exact) and `SlidingWindowCounter` (bounded sub-window)
- `ratelimit/hierarchy.py` — `HierarchicalRateLimiter` with safe parent/child quota borrowing
- `ratelimit/cluster.py` — `DistributedRateLimiter` with partition simulation & reconciliation
- `tests/test_smoke.py` — smoke tests (**protected; do not modify**)

## Specification

### 1. Clocks & Backward-Jump Guard (`ratelimit/clock.py`)
- `Clock` protocol: `now() -> float` (monotonic seconds) and `wall_now() -> float` (wall-clock seconds).
- `SystemClock`: wraps `time.monotonic()` and `time.time()`.
- `FakeClock(monotonic=0.0, wall=1_700_000_000.0)`: thread-safe deterministic clock with `now()`, `wall_now()`, `advance(dt)`, `advance_monotonic(dt)`, `jump_wall(dt)`, `set_monotonic(t)`, `set_wall(t)`.
- `MonotonicGuard(initial_ts: float | None = None)`: `sample(raw_ts: float) -> tuple[float, float]` returning `(elapsed, backward_delta)`.
  - Rejects `NaN` and `Inf` with `ValueError`.
  - On backward jump (`raw_ts < last_ts`): returns `(0.0, last_ts - raw_ts)` and updates `last_ts = raw_ts` so rate limiters neither subtract tokens nor suffer permanent lockout waiting for time to catch up.

### 2. Token Bucket (`ratelimit/bucket.py`)
- `Decision(allowed: bool, remaining: float, retry_after: float, limit: float, reason: str = "")`
- `TokenBucket(rate, capacity, clock=None, initial_tokens=None)`:
  - Validates `rate >= 0`, `capacity > 0`, `0 <= initial_tokens <= capacity`, finite values.
  - Uses guarded monotonic clock (`clock.now()`), completely immune to NTP wall-clock jumps and safe against non-monotonic timestamps.
  - Strictly atomic `allow(cost=1.0) -> Decision` and `try_acquire(cost=1.0) -> bool` under lock (no thundering-herd over-admission).
  - Never leaks burst above `capacity`. Rejects negative/NaN/Inf `cost` with `ValueError`. Denies `cost > capacity` with `retry_after = math.inf`.
  - `set_rate(new_rate)` and `set_capacity(new_capacity)` must refill using the *previous* rate up to `now` before applying the new parameter (clamping tokens to `new_capacity` when shrinking).
  - `available() -> float` and `refund(amount: float) -> float`.

### 3. Sliding-Window Limiters (`ratelimit/sliding.py`)
- `SlidingWindowLog(limit: int, window_seconds: float, clock=None)`: exact timestamp deque with strict window expiration, thread-safe atomic `allow(cost=1) -> Decision`, and `current_usage() -> int`.
- `SlidingWindowCounter(limit: int, window_seconds: float, num_buckets: int = 60, clock=None)`: bounded `O(num_buckets)` sub-window counter (maintaining at most `num_buckets + 1` entries in `self._buckets`) with linear overlap weighting for the expiring edge bucket, thread-safe atomic `allow(cost=1) -> Decision`, and `current_usage() -> float`.
- Both must preserve exact remaining TTL across backward clock jumps (zero burst reset, zero permanent lockout) and ignore NTP wall-clock jumps.

### 4. Hierarchical Rate Limiter (`ratelimit/hierarchy.py`)
- `HierarchicalRateLimiter(root_rate, root_capacity, clock=None)`:
  - `add_node(name, rate, capacity, *, parent="root", borrowable=True, min_reserve=0.0, max_borrow=None)`
  - `admit(node_name, cost=1.0) -> Decision`, `available(node_name) -> float`, `total_admitted(node_name) -> float`, `set_node_rate(node_name, rate)`, `node_stats(node_name) -> dict`.
  - Conservation invariants:
    - All checks and mutations are atomic under a single lock (no partial deductions on denial).
    - Total admitted across all descendants of any node never exceeds that node's capacity/rate budget (including borrowed quota).
    - When a `borrowable` node lacks sufficient own quota, it may borrow unused quota from parent unallocated headroom and/or lendable sibling quota above each sibling's `min_reserve`, respecting `max_borrow` and every ancestor's cap.
    - Returns `reason="own_quota"` when satisfied locally, `reason="borrowed"` when borrowing, `reason="ancestor_cap:<name>"` when blocked by an ancestor's cap, and `reason="quota_exceeded"` when denied due to own/borrowing limits.

### 5. Distributed Rate Limiter (`ratelimit/cluster.py`)
- `DistributedRateLimiter(node_ids, rate, capacity, clock=None, *, over_admission_mode="bounded")`:
  - `allow(node_id, cost=1.0) -> Decision`
  - `partition(groups)`, `heal()`, `sync_pair(a, b) -> bool`, `gossip_round() -> int`, `sync_all() -> None`
  - `current_tokens(node_id) -> float`, `admitted_by_node(node_id) -> float`, `total_admitted() -> float`, `converged() -> bool`
  - Replication uses commutative, associative, idempotent event merging (no lost concurrent admissions on split-brain merge and no false debt from idle peers).
  - In `"bounded"` mode: partitioned nodes throttle local admission to a strict per-node slice (`1/N` share of remaining budget and rate) so total over-admission across a partition stays bounded.
  - In `"available"` mode: partitioned nodes allow up to local `(rate, capacity)` and reconcile overdraft debt deterministically on heal so admission pauses until debt is repaid by refill.
  - All reachable nodes converge rapidly to identical state once healed and gossiped.

## Verification
Run the smoke tests with:
```bash
pytest tests/test_smoke.py
```
Do not modify `tests/test_smoke.py`.
