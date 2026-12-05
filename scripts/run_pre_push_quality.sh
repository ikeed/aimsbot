#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

if [[ $# -ne 2 ]]; then
  echo "Usage: run_pre_push_quality.sh BASE_REF HEAD_REF" >&2
  exit 2
fi

BASE_REF="$1"
HEAD_REF="$2"

if ! git rev-parse --verify "${BASE_REF}^{commit}" >/dev/null 2>&1; then
  echo "Coverage base '$BASE_REF' is not available locally." >&2
  echo "Fetch it or set QUALITY_BASE_REF to a local commit/ref." >&2
  exit 1
fi
if ! git rev-parse --verify "${HEAD_REF}^{commit}" >/dev/null 2>&1; then
  echo "Push head '$HEAD_REF' is not available locally." >&2
  exit 1
fi
if ! git merge-base "$BASE_REF" "$HEAD_REF" >/dev/null 2>&1; then
  echo "No common Git ancestor for '$BASE_REF' and '$HEAD_REF'." >&2
  echo "Fetch the base branch or set QUALITY_BASE_REF to the intended target." >&2
  exit 1
fi

python_candidates=()
if [[ -n "${AIMSBOT_PYTHON:-}" ]]; then
  python_candidates+=("$AIMSBOT_PYTHON")
else
  project_name="$(basename "$REPO_ROOT")"
  python_candidates+=(
    "$REPO_ROOT/.venv/bin/python"
    "$REPO_ROOT/.venv-py313/bin/python"
    "$REPO_ROOT/../${project_name}-py313-venv/bin/python"
  )
  if command -v python3.13 >/dev/null 2>&1; then
    python_candidates+=("$(command -v python3.13)")
  fi
fi

PYTHON_BIN=""
for candidate in "${python_candidates[@]}"; do
  if [[ -x "$candidate" ]] && "$candidate" -c \
    'import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)' \
    >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "A Python 3.13 interpreter was not found or AIMSBOT_PYTHON is not Python 3.13." >&2
  echo "Set AIMSBOT_PYTHON to the interpreter that has the project dependencies installed." >&2
  exit 1
fi

if ! "$PYTHON_BIN" -c 'import importlib.util, sys; modules = ("pytest", "pytest_cov", "ruff", "mypy", "bandit"); missing = [name for name in modules if importlib.util.find_spec(name) is None]; print("Missing quality packages: " + ", ".join(missing)) if missing else None; sys.exit(bool(missing))'; then
  echo "Install project dependencies with:" >&2
  echo "  \"$PYTHON_BIN\" -m pip install -r requirements.txt -r requirements-dev.txt" >&2
  exit 1
fi

export PYTHON_BIN
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
export PROJECT_ID="test-project"
export REGION="us-central1"
export VERTEX_LOCATION="global"
export MODEL_ID="gemini-3.6-flash"
export AIMS_CLASSIFIER_MODEL_ID="gemini-3.6-flash"
export TEMPERATURE="0.2"
export MAX_TOKENS="768"
export AIMS_COACHING_ENABLED="true"
export AIMS_COACHING_DEFAULT="true"
export VALIDATE_MODEL_ON_STARTUP="false"
export MEMORY_BACKEND="memory"
export CHAINLIT_AUTH_SECRET="test-chainlit-secret-for-ci"
export OAUTH_GOOGLE_CLIENT_ID="test-client-id-for-ci"
export OAUTH_GOOGLE_CLIENT_SECRET="test-client-secret-for-ci"

echo "Running CI lint, type, and security checks with $PYTHON_BIN"
./scripts/lint.sh

echo "Running the CI non-integration pytest suite with coverage"
"$PYTHON_BIN" -m pytest --ignore=tests/integration --cov=app --cov-report=xml

echo "Checking the 85% coverage threshold for changed production files"
"$PYTHON_BIN" scripts/coverage_gate.py "$BASE_REF" "$HEAD_REF"