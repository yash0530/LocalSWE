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

JUNIT="$OUT/hidden_junit.xml"
rm -f "$JUNIT"
FUNC_PASS=false
if PYTHONPATH="$WORK" "$PY" -m pytest -q --junitxml="$JUNIT" "$TESTS_DIR/test_hidden.py"; then
  FUNC_PASS=true
fi

"$PY" - "$JUNIT" "$SCOPE_PASS" "$REG_PASS" "$FUNC_PASS" "$OUT" <<'PY'
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

junit_path = Path(sys.argv[1])
scope_pass = sys.argv[2] == "true"
reg_pass = sys.argv[3] == "true"
func_pass = sys.argv[4] == "true"
out_dir = Path(sys.argv[5])

hidden_total = 0
hidden_passed = 0
if junit_path.is_file():
    try:
        tree = ET.parse(junit_path)
        root = tree.getroot()
        suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
        for suite in suites:
            tests = int(suite.attrib.get("tests", 0))
            failures = int(suite.attrib.get("failures", 0))
            errors = int(suite.attrib.get("errors", 0))
            skipped = int(suite.attrib.get("skipped", 0))
            hidden_total += tests
            hidden_passed += max(0, tests - failures - errors - skipped)
    except Exception:
        hidden_total = 0
        hidden_passed = 0

if hidden_total <= 0:
    func_pass = False
    partial_score = 0.0
else:
    partial_score = round(hidden_passed / hidden_total, 4)

all_ok = scope_pass and reg_pass and func_pass and (hidden_passed == hidden_total) and (hidden_total > 0)
reward = 1 if all_ok else 0
(out_dir / "reward.txt").write_text(str(reward))

report = {
    "functional_pass": bool(func_pass and hidden_total > 0),
    "reverse_test_pass": None,
    "regression_pass": bool(reg_pass),
    "scope_pass": bool(scope_pass),
    "blockers_passed": bool(all_ok),
    "reward": reward,
    "hidden_passed": int(hidden_passed),
    "hidden_total": int(hidden_total),
    "partial_score": float(partial_score),
}
(out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n")
PY
exit 0
