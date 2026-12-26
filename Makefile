# Misc
python_version ?= 3.12  # Lowest compatible version (see pyproject.toml requires-python)

version:
	@bash ./cicd/version.sh -g . -c

version-full:
	@bash ./cicd/version.sh -g . -c -m

version-pypi:
	@bash ./cicd/version.sh -g .

# ============================================================================
# Installation
# ============================================================================

install-sys:
	brew install shellcheck

install:
	uv venv --python $(python_version) --allow-existing
	$(MAKE) install-deps
	$(MAKE) install-seek

# Code search using seek (trigram index via zoekt, sub-second queries)
# Usage: seek "pattern" (on PATH via direnv)
# See: https://github.com/dualeai/seek
install-seek:
	@curl -sSfL https://raw.githubusercontent.com/dualeai/seek/main/install.sh | sh

install-deps:
	uv sync --extra dev

# ============================================================================
# Upgrade (auto-called targets for dependency updates)
# ============================================================================

upgrade:
	uv lock --upgrade --refresh

# ============================================================================
# Building
# ============================================================================

# Fetch today's source lists into downloads/ (about 120 MB).
download:
	rm -rf downloads
	uv run python scripts/build_database.py download downloads

# Build build/whofrom.lmdb and build/sources.json from downloads/.
# The folder build/ exists after the first run: without this line, make would call it up to date.
.PHONY: build
build:
	uv run python scripts/build_database.py build downloads build

# ============================================================================
# Testing
# ============================================================================

test:
	$(MAKE) test-static
	$(MAKE) test-func

test-static:
	uv run ruff format --check .
	uv run ruff check .
	uv run pyright .
	uv run -m vulture src/ scripts/ --min-confidence 80
	shellcheck cicd/*.sh
	$(MAKE) test-package

# Build the sdist and wheel into a temporary folder, then run the twine check of
# release.yml (Verify build artifacts): a build-backend or metadata-version change
# fails here, before the merge, not at release time.
test-package:
	@out=$$(mktemp -d) && \
		{ uv build --out-dir "$$out" && uv run twine check "$$out"/*; rc=$$?; rm -rf "$$out"; exit $$rc; }

# Needs the data file: run `make download build` first
test-func:
	uv run pytest tests/ -v -n auto

# ============================================================================
# Linting
# ============================================================================

lint:
	uv run ruff format .
	uv run ruff check --fix .

# ============================================================================
# Cleanup
# ============================================================================

clean:
	rm -rf build downloads .pytest_cache .coverage htmlcov
