PYTHON ?= python3.13
VENV := .venv
BIN := $(VENV)/bin

.PHONY: types-update venv install install-dev run app models clean \
        check ci test types doctor monitor deploy

# Create virtual environment.
# uv is the documented path (scripts/install.sh:28 tells you to run
# `uv venv && uv sync`, and uv.lock is committed); pip is the fallback.
venv:
	@if command -v uv >/dev/null 2>&1; then uv venv; \
	else $(PYTHON) -m venv $(VENV) && $(BIN)/pip install --upgrade pip; fi

# Install with Metal GPU support for llama.cpp
install: venv
	CMAKE_ARGS="-DGGML_METAL=on" $(BIN)/pip install -e .

install-dev: venv
	CMAKE_ARGS="-DGGML_METAL=on" $(BIN)/pip install -e ".[dev]"

# ── checks ────────────────────────────────────────────────────────────────
# check : fast, run constantly (also fires from the Claude Code Stop hook)
# ci    : the full gate — exactly what .github/workflows/ci.yml runs
# test  : just the test suite
check:
	scripts/check.sh

ci:
	scripts/ci.sh

test:
	$(BIN)/python -m pytest

# types : pyright, gated on the ratchet in typing-baseline.json.
#         `make types-update` re-records the baseline after you fix something.
types:
	$(BIN)/python scripts/typecheck.py

types-update:
	$(BIN)/python scripts/typecheck.py --update

# ── operations ────────────────────────────────────────────────────────────
# doctor  : is this machine set up to run LocalAI right now?
# monitor : what has gone wrong in the logs that nobody has looked at?
# deploy  : restart only the agents your changes affect, then verify
doctor:
	$(BIN)/python -m localai.doctor

monitor:
	$(BIN)/python -m localai.logscan --since-last

deploy:
	scripts/deploy.sh

run:
	$(BIN)/python -m localai

# models : fetch the Piper voice this repo owns (derived from your config,
#          so it can never drift from it) and report the status of the
#          auto-fetched and oMLX-provided models. Verify with `make doctor`.
models:
	$(BIN)/python scripts/download_models.py

# Build standalone .app bundle (gets its own Accessibility permission entry)
app:
	$(BIN)/pip install py2app
	$(BIN)/python setup_app.py py2app --dist-dir dist
	@echo ""
	@echo "Built: dist/LocalAI.app"
	@echo "Move it to /Applications, then grant only LocalAI Accessibility permissions."
	@echo "  open dist/"

clean:
	rm -rf build/ dist/ *.egg-info src/*.egg-info $(VENV)
