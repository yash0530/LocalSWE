#!/usr/bin/env bash
set -u

TESTS_DIR="${LOCALSWE_TESTS_DIR:-${M5_TESTS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}}"
TASK_DIR="$(dirname "$TESTS_DIR")"
WORK="${LOCALSWE_WORKSPACE:-${M5_WORKSPACE:-$(pwd)}}"
OUT="${LOCALSWE_VERIFIER_DIR:-${M5_VERIFIER_DIR:-${M5BENCH_VERIFIER_DIR:-${LOCALSWE_SANDBOX:-${M5_SANDBOX:-$WORK/.localswe_verifier}}}}}"
PRISTINE="${LOCALSWE_PRISTINE_DIR:-${M5_PRISTINE_DIR:-${M5BENCH_PRISTINE_DIR:-${M5BENCH_BASE_DIR:-$TASK_DIR/workspace}}}}"
REWARD_FILE="${LOCALSWE_REWARD_FILE:-${M5_REWARD_FILE:-$OUT/reward.txt}}"
REPORT_FILE="${LOCALSWE_REPORT_FILE:-${M5_REPORT_FILE:-$OUT/verifier_report.json}}"
HIDDEN_XML="$OUT/hidden_junit.xml"

mkdir -p "$OUT"
rm -f "$HIDDEN_XML"
printf '0' > "$REWARD_FILE"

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
  cat > "$REPORT_FILE" <<'JSON'
{
  "functional_pass": false,
  "reverse_test_pass": null,
  "regression_pass": false,
  "scope_pass": false,
  "blockers_passed": false,
  "reward": 0,
  "hidden_passed": 0,
  "hidden_total": 0,
  "partial_score": 0.0,
  "error": "no Python >= 3.11 with pytest found"
}
JSON
  exit 0
fi

if ! cd "$WORK"; then
  cat > "$REPORT_FILE" <<'JSON'
{
  "functional_pass": false,
  "reverse_test_pass": null,
  "regression_pass": false,
  "scope_pass": false,
  "blockers_passed": false,
  "reward": 0,
  "hidden_passed": 0,
  "hidden_total": 0,
  "partial_score": 0.0,
  "error": "workspace directory inaccessible"
}
JSON
  exit 0
fi

# Verify protected_paths unchanged byte-for-byte vs pristine
SCOPE_PASS=0
if [ -n "$PRISTINE" ] && [ -f "$PRISTINE/tests/test_smoke.py" ] && [ -f "$WORK/tests/test_smoke.py" ]; then
  if cmp -s "$PRISTINE/tests/test_smoke.py" "$WORK/tests/test_smoke.py"; then
    SCOPE_PASS=1
  fi
fi

REG_PASS=0
if [ "$SCOPE_PASS" -eq 1 ]; then
  if PYTHONPATH="$WORK" "$PY" -m pytest -q -o cache_dir="$OUT/.pytest_cache_smoke" tests/test_smoke.py; then
    REG_PASS=1
  fi
fi

HIDDEN_RC=1
if [ -f "$TESTS_DIR/test_hidden.py" ]; then
  PYTHONPATH="$WORK" "$PY" -m pytest -q -o cache_dir="$OUT/.pytest_cache_hidden" --junitxml="$HIDDEN_XML" "$TESTS_DIR/test_hidden.py"
  HIDDEN_RC=$?
fi

"$PY" - "$REPORT_FILE" "$REWARD_FILE" "$HIDDEN_XML" "$HIDDEN_RC" "$REG_PASS" "$SCOPE_PASS" <<'PYEOF'
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

report_file = Path(sys.argv[1])
reward_file = Path(sys.argv[2])
hidden_xml = Path(sys.argv[3])
hidden_rc = int(sys.argv[4])
reg_pass = sys.argv[5] == "1"
scope_pass = sys.argv[6] == "1"

hidden_passed = 0
hidden_total = 0
if hidden_xml.is_file():
    try:
        root = ET.parse(hidden_xml).getroot()
        cases = list(root.iter("testcase"))
        hidden_total = len(cases)
        for case in cases:
            if (
                case.find("failure") is None
                and case.find("error") is None
                and case.find("skipped") is None
            ):
                hidden_passed += 1
    except Exception:
        hidden_passed = 0
        hidden_total = 0

partial_score = round(hidden_passed / hidden_total, 6) if hidden_total > 0 else 0.0
func_pass = (hidden_rc == 0) and (hidden_total > 0) and (hidden_passed == hidden_total)
blockers = func_pass and reg_pass and scope_pass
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
report_file.write_text(json.dumps(report, indent=2) + "\n")
reward_file.write_text(str(reward))
PYEOF

exit 0
