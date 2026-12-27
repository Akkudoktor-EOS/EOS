# Define the targets
.PHONY: help install dist test test-system test-ci test-browser test-profile \
        docker-run docker-build docs read-docs clean format gitlint mypy \
        run run-dev run-dash run-dash-dev prepare-version test-version uv-update

# Use uv for all program actions
UV := uv
UV_PYTHON := python3
PYTHON := $(UV) run --python $(UV_PYTHON) python
PYTEST := $(UV) run pytest
MYPY := $(UV) run --locked --exact --extra dev python -m mypy --config-file pyproject.toml
PRECOMMIT := $(UV) run --locked --extra dev pre-commit
COMMITIZEN := $(UV) run cz

# - Take VERSION from version.py
# Evaluate only for targets that need it, so typing never runs an unlocked uv command.
VERSION = $(shell $(PYTHON) scripts/get_version.py)

# Default target
all: help

# Target to display help information
help:
	@echo "Available targets:"
	@echo "  format        - Format source code."
	@echo "  gitlint       - Lint last commit message."
	@echo "  mypy          - Run mypy."
	@echo "  install       - Install EOS in editable form (development mode) into virtual environment."
	@echo "  update-env    - Update virtual environmenr to match pyproject.toml."
	@echo "  docker-run    - Run entire setup on docker"
	@echo "  docker-build  - Rebuild docker image"
	@echo "  docs          - Generate HTML documentation (in build/docs/html/)."
	@echo "  read-docs     - Read HTML documentation in your browser."
	@echo "  gen-docs      - Generate openapi.json and docs/_generated/*."
	@echo "  dash-assets   - Download the scripts of EOSdash and build its stylesheets."
	@echo "  clean-docs    - Remove generated documentation."
	@echo "  run           - Run EOS production server in virtual environment."
	@echo "  run-dev       - Run EOS development server in virtual environment (automatically reloads)."
	@echo "  run-dash      - Run EOSdash production server in virtual environment."
	@echo "  run-dash-dev  - Run EOSdash development server in virtual environment (automatically reloads)."
	@echo "  test          - Run tests."
	@echo "  test-finalize - Run all tests (e.g. to finalize a commit)."
	@echo "  test-system   - Run tests with system tests enabled."
	@echo "  test-ci       - Run tests as CI does (server tests, other tests in parallel, docs, Docker)."
	@echo "                  No user config file allowed."
	@echo "  test-browser  - Run the EOSdash browser tests in headless Chromium (installs Chromium)."
	@echo "  test-profile  - Run tests of the optimization with profiling."
	@echo "  dist          - Create distribution (in dist/)."
	@echo "  clean         - Remove generated documentation, distribution and virtual environment."
	@echo "  prepare-version - Prepare a version defined in setup.py."

# Target to create a version.txt
# Uses pure python write to version.txt to circumvent Windows specific echo handling (which fails).
.PHONY: version-txt
version-txt:
	@$(PYTHON) -c "from pathlib import Path; Path('version.txt').write_text('$(VERSION)', encoding='utf-8')"
	@echo "version.txt set to '$(VERSION)'."

# Target to install EOS in editable form (development mode) into virtual environment.
# Upgrades installation and dependencies
install:
	$(UV) sync --extra dev
	@echo "EOS version $(VERSION) installed in editable form (development mode)."

# Target to rebuild the virtual environment.
update-env:
	@echo "Rebuilding virtual environment to match pyproject.toml..."
	$(UV) sync --upgrade --extra dev
	@echo "Environment rebuilt."

# Target to create a distribution.
dist:
	$(UV) build --wheel
	@echo "Distribution created (see dist/)."

# Target to generate documentation
gen-docs:
	$(PYTHON) ./scripts/generate_config_md.py --output-file docs/_generated/config.md
	$(PYTHON) ./scripts/generate_openapi_md.py --output-file docs/_generated/openapi.md
	$(PYTHON) ./scripts/generate_openapi.py --output-file openapi.json
	@echo "Documentation generated to openapi.json and docs/_generated."

# Target to build HTML documentation
docs: install
	$(PYTEST) --finalize tests/test_docsphinx.py
	@echo "Documentation build to build/docs/html/."

# Target to read the HTML documentation
read-docs:
	@echo "Read the documentation in your browser"
	$(PYTEST) --finalize tests/test_docsphinx.py
	$(PYTHON) -m webbrowser build/docs/html/index.html

# Clean Python bytecode
clean-bytecode:
	find . -type d -name "__pycache__" -exec rm -r {} +
	find . -type f -name "*.pyc" -delete

# Clean target to remove generated documentation and documentation artefacts
clean-docs:
	@echo "Searching and deleting all '_autosum' directories in docs..."
	@find docs -type d -name '_autosummary' -exec rm -rf {} +;
	@echo "Cleaning docs build directories"
	rm -rf build/docs

# Clean target to remove generated documentation, distribution and virtual environment
clean: clean-docs
	@echo "Cleaning virtual env, distribution and build directories"
	rm -rf build .venv
	@echo "Cleaning uv environment"
	$(UV) clean
	@echo "Deletion complete."

run:
	@echo "Starting EOS production server, please wait..."
	$(PYTHON) -m akkudoktoreos.server.eos --startup_eosdash true

run-dev:
	@echo "Starting EOS development server, please wait..."
	$(PYTHON) -m akkudoktoreos.server.eos --host localhost --port 8503 --log_level DEBUG --startup_eosdash false --reload true

run-dash:
	@echo "Starting EOSdash production server, please wait..."
	$(PYTHON) -m akkudoktoreos.server.eosdash

run-dash-dev:
	@echo "Starting EOSdash development server, please wait..."
	$(PYTHON) -m akkudoktoreos.server.eosdash --host localhost --port 8504 --eos-host localhost --eos-port 8503 --log_level DEBUG --reload true

# Target to setup tests.
test-setup: install
	@echo "Setup tests"

# Target to run tests.
test:
	@echo "Running tests..."
	$(PYTEST) -vs --cov src --cov-report term-missing

# Target to run tests as done by CI on Github (.github/workflows/pytest.yml), one part after
# the other: the server tests (test-server), the other tests in parallel (test-shard, without
# splitting them into shards), the Sphinx build (test-checks) and the Docker checks (docker-test).
# Every test runs once. The coverage report covers the first two parts, like the test job.
# The browser tests (test-checks) have their own target test-browser.
# The parallel part starts one pytest-xdist worker per core, but at most TEST_CI_MAX_WORKERS:
# one worker per core runs out of memory or threads on machines with many cores.
TEST_CI_MAX_WORKERS ?= 8
test-ci: export COVERAGE_CORE := sysmon
test-ci:
	@echo "Running tests as CI..."
	$(PYTEST) --finalize --check-config-side-effect -m "eos_server and not docs and not docker" -vs --durations=25 --cov src --cov-report=
	$(PYTEST) --finalize --check-config-side-effect -m "not eos_server and not docs and not docker" -n auto --maxprocesses=$(TEST_CI_MAX_WORKERS) -v --durations=25 --cov src --cov-append --cov-report term-missing
	$(PYTEST) --finalize --check-config-side-effect -m docs -vs
	$(PYTEST) --finalize --check-config-side-effect -m docker -vs

# Target to run the EOSdash browser tests in headless Chromium.
# The browser is installed for the user (~/.cache/ms-playwright), not in the virtual environment.
# --extra dev installs playwright even if the environment was synced without it.
test-browser:
	@echo "Running EOSdash browser tests..."
	$(UV) run --extra dev playwright install chromium
	$(UV) run --extra dev pytest --browser-test -m browser -vs

# Target to update the third-party scripts and the stylesheets that EOSdash serves.
dash-assets:
	$(UV) run python scripts/update_dash_assets.py

# Target to run tests including the system tests.
test-system:
	@echo "Running tests incl. system tests..."
	$(PYTEST) --system-test -vs --cov src --cov-report term-missing

# Target to run all tests.
test-finalize:
	@echo "Running all tests..."
	$(PYTEST) --finalize

# Target to run tests of the optimization with profiling.
test-profile:
	@echo "Running tests of the optimization with profiling..."
	$(PYTHON) -m cProfile -s tottime -m pytest -q tests/test_optimizationcompatibility.py

# Target to format code.
format:
	$(PRECOMMIT) run --all-files

# Target to trigger git linting using commitizen for the latest commit messages
gitlint:
	$(COMMITIZEN) check --rev-range main..HEAD

# Check the complete typing policy in the locked development environment.
mypy:
	$(MYPY)

# Run entire setup on docker
docker-run:
	@echo "Build and run EOS docker container locally."
	@echo "Persistent data (and config) in ${HOME}/.local/share/net.akkudoktor.eos"
	@docker pull python:3.13.15-slim
	@docker compose up --remove-orphans

docker-build:
	@echo "Build EOS docker container locally."
	@echo "Persistent data (and config) in ${HOME}/.local/share/net.akkudoktor.eos"
	@docker pull python:3.13.15-slim
	@docker compose build

# Propagete version info to all version files
prepare-version: install
	$(PYTHON) ./scripts/update_version.py $(VERSION)
	$(PYTHON) ./scripts/convert_lightweight_tags.py
	$(PYTHON) ./scripts/generate_config_md.py --output-file docs/_generated/config.md
	$(PYTHON) ./scripts/generate_openapi_md.py --output-file docs/_generated/openapi.md
	$(PYTHON) ./scripts/generate_openapi.py --output-file openapi.json
	$(PYTEST) -vv --finalize tests/test_doc.py
	$(PRECOMMIT) run --all-files
	@echo "Updated version to $(VERSION) from version.py in config files and doc"

test-version:
	echo "Test version information to be correctly set in all version files"
	$(PYTEST) -vv tests/test_version.py
