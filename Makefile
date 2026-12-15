PYTHON ?= python3.13
VENV := .venv
BIN := $(VENV)/bin
# `uv venv` makes a venv with no pip in it, so install through uv when it is
# there and through the venv's own pip otherwise.
PIP := $(shell command -v uv >/dev/null 2>&1 && echo "uv pip install --python $(BIN)/python" || echo "$(BIN)/pip install")

.PHONY: types-update venv install install-dev install-llama run app models clean \
        check ci test types doctor monitor deploy

# Create virtual environment.
# uv is the documented path (scripts/install.sh:28 tells you to run
# `uv venv && uv sync`, and uv.lock is committed); pip is the fallback.
# Leaves an existing .venv alone: it also holds the TCC-scoped LocalAI.app
# bundle (scripts/make-scoped-python.sh), which recreating it would delete.
venv:
	@if [ -x $(BIN)/python ]; then :; \
	elif command -v uv >/dev/null 2>&1; then uv venv --python $(PYTHON); \
	else $(PYTHON) -m venv $(VENV) && $(BIN)/pip install --upgrade pip; fi

# Install the supported path: oMLX does the LLM, mlx-whisper does STT on
# Metal. llama-cpp-python (the deprecated in-process LLM backend) is not
# built — `make install-llama` adds it.
install: venv
	$(PIP) -e ".[mlx]"

install-dev: venv
	$(PIP) -e ".[mlx,dev]"

# Optional: the deprecated `llm_backend: "local"`, compiled with Metal.
install-llama: venv
	CMAKE_ARGS="-DGGML_METAL=on" $(PIP) -e ".[mlx,llama]"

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
