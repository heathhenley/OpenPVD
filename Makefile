AREA ?= downtown

.PHONY: setup inspect data dev test smoke build preview

setup:
	uv sync --locked
	npm --prefix web ci

inspect:
	uv run python -m pipeline.inventory $(AREA)

data:
	uv run python -m pipeline.build $(AREA)

dev:
	npm --prefix web run dev

smoke: build
	@npm --prefix web run preview -- --port 4173 --strictPort & pid=$$!; trap "kill $$pid" EXIT; sleep 2; cd web && node smoke.mjs

test:
	uv run pytest -q
	npm --prefix web run check

build:
	npm --prefix web run build

preview: build
	npm --prefix web run preview
