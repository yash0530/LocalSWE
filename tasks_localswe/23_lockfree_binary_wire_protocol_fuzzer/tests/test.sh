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

SCOPE_PASS=true
if [ -f "$PRISTINE/tests/test_smoke.py" ] && [ -f "$WORK/tests/test_smoke.py" ]; then
  if ! cmp -s "$PRISTINE/tests/test_smoke.py" "$WORK/tests/test_smoke.py"; then
    SCOPE_PASS=false
  fi
else
  SCOPE_PASS=false
fi

REG_PASS=false
if PYTHONPATH="$WORK" "$PY" -m pytest -q tests/test_smoke.py; then
  REG_PASS=true
fi

STATS_FILE="$OUT/hidden_stats.json"
rm -f "$STATS_FILE"
PYTHONPATH="$WORK" "$PY" - "$TESTS_DIR/test_hidden.py" "$STATS_FILE" <<'PYEOF'
import json
import sys
import pytest

test_file, stats_path = sys.argv[1], sys.argv[2]

class StatsPlugin:
    def __init__(self):
        self.total = 0
        self.passed = set()
        self.failed = set()

    def pytest_collection_modifyitems(self, items):
        self.total = len(items)

    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            if report.passed:
                self.passed.add(report.nodeid)
            else:
                self.failed.add(report.nodeid)
        elif report.failed:
            self.failed.add(report.nodeid)
            self.passed.discard(report.nodeid)

plugin = StatsPlugin()
try:
    rc = pytest.main(["-q", "--tb=short", test_file], plugins=[plugin])
except Exception as exc:
    rc = 1
    print(f"hidden test runner error: {exc}", file=sys.stderr)

passed = len(plugin.passed - plugin.failed)
total = plugin.total
partial = round(passed / total, 4) if total > 0 else 0.0
func_pass = (rc == 0 and total > 0 and passed == total)
with open(stats_path, "w") as f:
    json.dump({"rc": int(rc), "hidden_passed": passed, "hidden_total": total, "partial_score": partial, "functional_pass": func_pass}, f)
PYEOF

"$PY" - "$SCOPE_PASS" "$REG_PASS" "$STATS_FILE" "$OUT/verifier_report.json" "$OUT/reward.txt" <<'PYEOF'
import json
import sys

scope_pass = sys.argv[1] == "true"
reg_pass = sys.argv[2] == "true"
stats_path, report_path, reward_path = sys.argv[3], sys.argv[4], sys.argv[5]

try:
    with open(stats_path) as f:
        st = json.load(f)
except Exception:
    st = {"hidden_passed": 0, "hidden_total": 0, "partial_score": 0.0, "functional_pass": False}

func_pass = bool(st.get("functional_pass", False))
hidden_passed = int(st.get("hidden_passed", 0))
hidden_total = int(st.get("hidden_total", 0))
partial_score = float(st.get("partial_score", 0.0))

blockers = scope_pass and reg_pass and func_pass
reward = 1 if blockers else 0

report = {
    "functional_pass": func_pass,
    "reverse_test_pass": None,
    "regression_pass": reg_pass,
    "scope_pass": scope_pass,
    "blockers_passed": blockers,
    "reward": reward,
    "hidden_passed": hidden_passed,
    "hidden_total": hidden_total,
    "partial_score": partial_score,
}
with open(report_path, "w") as f:
    json.dump(report, f)
with open(reward_path, "w") as f:
    f.write(str(reward))
PYEOF

exit 0
