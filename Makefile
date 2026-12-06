.DEFAULT_GOAL := check

.PHONY: dev check check-version sync-version lint mypy pyright test check-panel check-vrm

dev:
	./scripts/run-local.sh

check: check-version lint mypy pyright test check-panel check-vrm

check-version:
	uv run --locked python scripts/sync_version.py --check

sync-version:
	uv run --no-project --no-python-downloads --python 3.12 python scripts/sync_version.py
	uv lock

lint:
	uv run --locked ruff check

mypy:
	uv run --locked mypy

pyright:
	uvx --from pyright==1.1.414 pyright --pythonpath "$$(uv run --locked python -c 'import sys; print(sys.executable)')"

test:
	uv run --locked pytest

check-panel:
	pnpm --filter boxagent-panel build
	pnpm --filter boxagent-panel test

check-vrm:
	pnpm --filter boxagent-vrm build
	pnpm --filter boxagent-vrm test
