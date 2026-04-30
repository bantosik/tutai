PYTHON ?= python3.13
VENV := .venv
BIN := $(VENV)/bin

.PHONY: venv install install-dev run app download-models clean

# Create virtual environment
venv:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip

# Install with Metal GPU support for llama.cpp
install: venv
	CMAKE_ARGS="-DGGML_METAL=on" $(BIN)/pip install -e .

install-dev: venv
	CMAKE_ARGS="-DGGML_METAL=on" $(BIN)/pip install -e ".[dev]"

run:
	$(BIN)/python -m localai

download-models:
	$(BIN)/python scripts/download_models.py

download-llm:
	$(BIN)/python scripts/download_models.py --components llm

download-tts:
	$(BIN)/python scripts/download_models.py --components tts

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
