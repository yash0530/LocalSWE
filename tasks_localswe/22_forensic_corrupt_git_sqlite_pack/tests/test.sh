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

XML_TMP="$(mktemp "${TMPDIR:-/tmp}/m5_hidden_XXXXXX.xml")"
trap 'rm -f "$XML_TMP"' EXIT

FUNC_PASS=false
if M5_WORKSPACE="$WORK" M5_PRISTINE_DIR="$PRISTINE" PYTHONPATH="$WORK" "$PY" -m pytest -q --junitxml="$XML_TMP" "$TESTS_DIR/test_hidden.py"; then
  FUNC_PASS=true
fi

"$PY" - "$OUT" "$SCOPE_PASS" "$REG_PASS" "$FUNC_PASS" "$XML_TMP" <<'PYEOF'
import json, sys, xml.etree.ElementTree as ET
from pathlib import Path

out_dir = Path(sys.argv[1])
scope_pass = sys.argv[2] == "true"
reg_pass = sys.argv[3] == "true"
func_pass = sys.argv[4] == "true"
xml_path = Path(sys.argv[5])

hidden_total = 0
hidden_passed = 0
if xml_path.is_file() and xml_path.stat().st_size > 0:
    try:
        root = ET.parse(xml_path).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        for s in suites:
            tests = int(s.attrib.get("tests", 0))
            failures = int(s.attrib.get("failures", 0))
            errors = int(s.attrib.get("errors", 0))
            skipped = int(s.attrib.get("skipped", 0))
            hidden_total += tests
            hidden_passed += max(0, tests - failures - errors - skipped)
    except ET.ParseError:
        pass

if hidden_total > 0:
    partial_score = round(hidden_passed / hidden_total, 4)
else:
    partial_score = 1.0 if func_pass else 0.0

if hidden_total == 0 or hidden_passed != hidden_total:
    func_pass = False

blockers = scope_pass and reg_pass and func_pass
reward = 1 if blockers else 0
(out_dir / "reward.txt").write_text(str(reward))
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
(out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n")
PYEOF
exit 0
