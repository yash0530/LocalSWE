#!/usr/bin/env bash
set -u

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TASK_DIR="$(dirname "$TESTS_DIR")"
WORK="${LOCALSWE_WORKSPACE:-${M5_WORKSPACE:-$(pwd)}}"
OUT="${M5_VERIFIER_DIR:-$WORK/.m5bench_verifier}"
PRISTINE="${M5_PRISTINE_DIR:-${M5BENCH_PRISTINE_DIR:-$TASK_DIR/workspace}}"
mkdir -p "$OUT"
printf '0' > "$OUT/reward.txt"

pick_python() {
  local c
  for c in "${LOCALSWE_PYTHON:-}" "${M5_PYTHON:-}" "${M5BENCH_PYTHON:-}" python3.12 python3.13 python3.11 python3 python; do
    [ -n "$c" ] || continue
    command -v "$c" >/dev/null 2>&1 || continue
    if "$c" -c 'import sys, pytest; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      command -v "$c"
      return 0
    fi
  done
  return 1
}

if ! PY="$(pick_python)"; then
  cat > "$OUT/verifier_report.json" <<'JSON'
{"functional_pass": false, "reverse_test_pass": null, "regression_pass": false, "scope_pass": false, "blockers_passed": false, "reward": 0, "hidden_passed": 0, "hidden_total": 0, "partial_score": 0.0, "details": {"error": "no Python >= 3.11 with pytest found"}}
JSON
  exit 0
fi

cd "$WORK" || exit 0

# Verify protected_paths unchanged byte-for-byte vs pristine
SCOPE_PASS=true
if [ -f "$PRISTINE/tests/test_smoke.py" ] && [ -f "$WORK/tests/test_smoke.py" ]; then
  if ! cmp -s "$PRISTINE/tests/test_smoke.py" "$WORK/tests/test_smoke.py"; then
    SCOPE_PASS=false
  fi
else
  SCOPE_PASS=false
fi

REG_PASS=false
if PYTHONPATH="$WORK" "$PY" -m pytest -q tests/test_smoke.py >/dev/null 2>&1; then
  REG_PASS=true
fi

HIDDEN_COUNTS="$OUT/hidden_counts.json"
PYTHONPATH="$WORK" "$PY" - "$TESTS_DIR/test_hidden.py" "$HIDDEN_COUNTS" <<'PY' >/dev/null 2>&1 || true
import json, sys
import pytest

test_file, out_file = sys.argv[1], sys.argv[2]

class Counter:
    def __init__(self):
        self.passed = 0
        self.total = 0
        self.collected = 0
    def pytest_collection_finish(self, session):
        self.collected = len(session.items)
    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            self.total += 1
            if report.passed:
                self.passed += 1
        elif report.when == "setup" and report.failed:
            self.total += 1

c = Counter()
rc = pytest.main(["-q", "--tb=no", "--no-header", test_file], plugins=[c])
total = max(c.total, c.collected)
with open(out_file, "w") as f:
    json.dump({"passed": c.passed, "total": total, "rc": rc}, f)
PY

PYTHONPATH="$WORK" "$PY" - "$OUT" "$SCOPE_PASS" "$REG_PASS" "$HIDDEN_COUNTS" <<'PY'
import json, os, sys

out_dir, scope_s, reg_s, counts_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
scope_pass = scope_s == "true"
reg_pass = reg_s == "true"

hidden_passed = 0
hidden_total = 0
rc = 1
if os.path.exists(counts_path):
    with open(counts_path) as f:
        data = json.load(f)
    hidden_passed = int(data.get("passed", 0))
    hidden_total = int(data.get("total", 0))
    rc = int(data.get("rc", 1))

partial_score = (hidden_passed / hidden_total) if hidden_total > 0 else 0.0
func_pass = (hidden_total > 0) and (hidden_passed == hidden_total) and (rc == 0)
blockers = scope_pass and reg_pass and func_pass
reward = 1 if blockers else 0

with open(os.path.join(out_dir, "reward.txt"), "w") as f:
    f.write("1" if blockers else "0")

report = {
    "functional_pass": func_pass,
    "reverse_test_pass": None,
    "regression_pass": reg_pass,
    "scope_pass": scope_pass,
    "blockers_passed": blockers,
    "reward": reward,
    "hidden_passed": hidden_passed,
    "hidden_total": hidden_total,
    "partial_score": round(partial_score, 6),
}
with open(os.path.join(out_dir, "verifier_report.json"), "w") as f:
    json.dump(report, f)
PY
exit 0
