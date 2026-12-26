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
# Testing
# ============================================================================

test:
	$(MAKE) test-static

test-static:
	uv run ruff format --check .
	uv run ruff check .
	uv run pyright .
	uv run -m vulture src/ --min-confidence 80
	shellcheck cicd/*.sh
	$(MAKE) test-package

# Build the sdist and wheel into a temporary folder, then run the twine check of
# release.yml (Verify build artifacts): a build-backend or metadata-version change
# fails here, before the merge, not at release time.
test-package:
	@out=$$(mktemp -d) && \
		{ uv build --out-dir "$$out" && uv run twine check "$$out"/*; rc=$$?; rm -rf "$$out"; exit $$rc; }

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
	rm -rf build
