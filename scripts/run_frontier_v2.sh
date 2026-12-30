#!/usr/bin/env bash
# M5-Frontier v2 — Reusable 1-command launcher for any Splash-served model.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${REPO_ROOT}/.venv/bin/python3"
TASKS_DIR="${REPO_ROOT}/tasks_frontier_v2"
EXT_BENCH="/Users/yash/.gemini/antigravity/brain/9c7dca0e-9578-4351-9072-9306b34cbeb9/scratch/ext_bench.py"
BENCH_CTL="/Users/yash/.gemini/antigravity/brain/9c7dca0e-9578-4351-9072-9306b34cbeb9/scratch/bench_ctl.py"
BENCH_LOGS="/Users/yash/.gemini/antigravity/brain/9c7dca0e-9578-4351-9072-9306b34cbeb9/scratch/bench_logs"

ARM_NAME=""
MODEL=""
MODEL_DIR=""
DRAFT_MODEL="none"
RESULTS_DIR="${REPO_ROOT}/results_frontier_v2"
REASONING_EFFORT="xhigh"
TEMP="1.0"
TOP_P="0.95"
TOP_K="20"
TRIALS="2"
MAX_CONTEXT="256K"
MAX_MEMORY="40G"
MAX_CACHE_DISK="64G"
ACTIVATIONS="auto"
KV_FORMAT=""
HARD_STOP_WIRED="49.0"
LANGUAGE_ONLY=0
MODEL_TOML=""
QUANT="unknown"
BPW="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --arm-name) ARM_NAME="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --model-dir) MODEL_DIR="$2"; shift 2 ;;
    --draft-model) DRAFT_MODEL="$2"; shift 2 ;;
    --results-dir) RESULTS_DIR="$2"; shift 2 ;;
    --reasoning-effort) REASONING_EFFORT="$2"; shift 2 ;;
    --temp) TEMP="$2"; shift 2 ;;
    --top-p) TOP_P="$2"; shift 2 ;;
    --top-k) TOP_K="$2"; shift 2 ;;
    --trials) TRIALS="$2"; shift 2 ;;
    --max-context) MAX_CONTEXT="$2"; shift 2 ;;
    --max-memory) MAX_MEMORY="$2"; shift 2 ;;
    --max-cache-disk) MAX_CACHE_DISK="$2"; shift 2 ;;
    --activations) ACTIVATIONS="$2"; shift 2 ;;
    --kv-format) KV_FORMAT="$2"; shift 2 ;;
    --hard-stop-wired-gb) HARD_STOP_WIRED="$2"; shift 2 ;;
    --language-only) LANGUAGE_ONLY=1; shift ;;
    --model-toml) MODEL_TOML="$2"; shift 2 ;;
    --quant) QUANT="$2"; shift 2 ;;
    --bpw) BPW="$2"; shift 2 ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$ARM_NAME" || -z "$MODEL" || -z "$MODEL_DIR" ]]; then
  echo "Required: --arm-name, --model, --model-dir" >&2
  exit 2
fi

SAMP="temperature=${TEMP},top_p=${TOP_P},top_k=${TOP_K},min_p=0.0"
mkdir -p "${RESULTS_DIR}/${ARM_NAME}" "$BENCH_LOGS"

cleanup() {
  "$PY" "$BENCH_CTL" stop || true
  rm -rf "/tmp/bench_splash_cache/${ARM_NAME}"
}
trap cleanup EXIT

"$PY" "$BENCH_CTL" stop
rm -rf "/tmp/bench_splash_cache/${ARM_NAME}"

SPLASH_ARGS=(
  start-splash
  --arm-name "$ARM_NAME"
  --model "$MODEL"
  --model-dir "$MODEL_DIR"
  --draft-model "${DRAFT_MODEL:-none}"
  --max-context "$MAX_CONTEXT"
  --max-memory "$MAX_MEMORY"
  --max-cache-disk "$MAX_CACHE_DISK"
  --activations "$ACTIVATIONS"
  --sampling-default "$SAMP"
  --default-reasoning-effort "$REASONING_EFFORT"
)
if [[ -n "$KV_FORMAT" ]]; then
  SPLASH_ARGS+=(--kv-format "$KV_FORMAT")
fi
if [[ "$LANGUAGE_ONLY" -eq 1 ]]; then
  SPLASH_ARGS+=(--language-only)
fi

"$PY" "$BENCH_CTL" "${SPLASH_ARGS[@]}"

BENCH_ARGS=(
  --track agentic
  --base-url http://127.0.0.1:8089
  --arm-name "$ARM_NAME"
  --results-dir "$RESULTS_DIR"
  --engine splash-1.9.2
  --quant "$QUANT"
  --bpw "$BPW"
  --tasks "$TASKS_DIR"
  --trials "$TRIALS"
  --reasoning-effort "$REASONING_EFFORT"
  --no-sampling-override
  --max-turns-override 250
  --timeout-override 14400
  --max-tokens-per-turn 65536
  --request-timeout-s 3600
  --hard-stop-wired-gb "$HARD_STOP_WIRED"
  --resume
  --validate
  --log-path "${BENCH_LOGS}/${ARM_NAME}.splash.log"
)
if [[ -n "$MODEL_TOML" ]]; then
  BENCH_ARGS+=(--model-toml "$MODEL_TOML")
fi

"$PY" "$EXT_BENCH" "${BENCH_ARGS[@]}"
"$PY" "${REPO_ROOT}/scripts/frontier_report.py" --results-dir "$RESULTS_DIR"
