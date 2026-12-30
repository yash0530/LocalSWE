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

JUNIT_XML="$OUT/hidden_junit.xml"
rm -f "$JUNIT_XML"
PYTEST_RC=1
PYTHONPATH="$WORK" "$PY" -m pytest -q --junitxml="$JUNIT_XML" "$TESTS_DIR/test_hidden.py"
PYTEST_RC=$?

HIDDEN_PASSED=0
HIDDEN_TOTAL=0
PARTIAL_SCORE=0.0
read -r HIDDEN_PASSED HIDDEN_TOTAL PARTIAL_SCORE < <("$PY" - "$JUNIT_XML" <<'PY'
import sys, xml.etree.ElementTree as ET
from pathlib import Path
p = Path(sys.argv[1])
if not p.is_file():
    print("0 0 0.0")
    raise SystemExit(0)
try:
    root = ET.parse(p).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    total = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failures = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    passed = max(0, total - failures - errors - skipped)
    score = round(passed / total, 6) if total > 0 else 0.0
    print(f"{passed} {total} {score}")
except Exception:
    print("0 0 0.0")
PY
)
rm -f "$JUNIT_XML"

FUNC_PASS=false
if [ "$PYTEST_RC" -eq 0 ] && [ "$HIDDEN_TOTAL" -gt 0 ] && [ "$HIDDEN_PASSED" -eq "$HIDDEN_TOTAL" ]; then
  FUNC_PASS=true
fi

BLOCKERS=false
REWARD=0
if [ "$SCOPE_PASS" = true ] && [ "$REG_PASS" = true ] && [ "$FUNC_PASS" = true ]; then
  BLOCKERS=true
  REWARD=1
  printf '1' > "$OUT/reward.txt"
fi

cat > "$OUT/verifier_report.json" <<JSON
{"functional_pass": $FUNC_PASS, "reverse_test_pass": null, "regression_pass": $REG_PASS, "scope_pass": $SCOPE_PASS, "blockers_passed": $BLOCKERS, "reward": $REWARD, "hidden_passed": $HIDDEN_PASSED, "hidden_total": $HIDDEN_TOTAL, "partial_score": $PARTIAL_SCORE}
JSON
exit 0
