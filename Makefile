# Hex World Atlas — common tasks. Run `make help` to list them.
PYTHON ?= python3

.PHONY: help setup data tiles dev build preview test lint all clean

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-8s %s\n", $$1, $$2}'

setup: ## Install Python and Node dependencies
	$(PYTHON) -m pip install -r requirements.txt
	npm ci

data: ## Generate height map + per-layer GeoJSON (data/terrain, data/world)
	$(PYTHON) pipeline/build_world.py

tiles: data ## Build PMTiles into web/public/tiles/ (needs tippecanoe)
	PYTHON=$(PYTHON) bash scripts/build_tiles.sh

dev: ## Run the map locally at http://localhost:5173
	npm run dev

build: tiles ## Build the static site into dist/
	npm run build

preview: ## Serve the built site from dist/
	npm run preview

test: ## Run pipeline tests
	$(PYTHON) -m pytest -q

lint: ## Lint the Python pipeline
	ruff check pipeline

all: test build ## Test, generate, tile and build everything

clean: ## Remove generated data, tiles and build output
	rm -rf data/world/*.geojson data/world/meta.json data/terrain/*.tif web/public/tiles dist
