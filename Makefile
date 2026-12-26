AREA ?= providence

.PHONY: setup inspect data records dev test smoke build preview deploy

setup:
	uv sync --locked
	npm --prefix web ci

inspect:
	uv run python -m pipeline.inventory $(AREA)

data:
	uv run python -m pipeline.build $(AREA)
	uv run python -m pipeline.records $(AREA)

# Refresh only the property records, zoning, stops and places, without rebuilding the 3D city.
records:
	rm -rf data/raw/records
	uv run python -m pipeline.records $(AREA)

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

# The built site, map data included, as the only commit on gh-pages. Each deploy replaces the last one.
PAGES = git --git-dir=data/work/pages.git --work-tree=web/dist

deploy: build
	test -f web/dist/data/$(AREA)/manifest.json
	rm -rf data/work/pages.git
	touch web/dist/.nojekyll
	$(PAGES) init -q -b gh-pages
	$(PAGES) add -A
	$(PAGES) commit -q -m "deploy: $$(git rev-parse HEAD)"
	$(PAGES) push --force "$$(git remote get-url origin)" gh-pages
	rm -rf data/work/pages.git
