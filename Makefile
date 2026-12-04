# Hex World Atlas — common tasks. Run `make help` to list them.
PYTHON ?= python3

.PHONY: help setup data dem5 coast water forest farmland brick carve pasture tiles routing dev build preview test lint all clean

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-8s %s\n", $$1, $$2}'

setup: ## Install Python and Node dependencies
	$(PYTHON) -m pip install -r requirements.txt
	npm ci

data: ## Generate height map + per-layer GeoJSON (data/terrain, data/world)
	$(PYTHON) pipeline/build_world.py

dem5: ## Build the 5 m height map (data/terrain/dem5.tif) on top of the 50 m world
	$(PYTHON) pipeline/build_dem5.py

coast: ## Trace the 1 m coastline (data/coast/coastline.geojson) along the shore
	$(PYTHON) pipeline/build_coast_hd.py

water: ## 1 m lakes and rivers with depth bands (data/water/); after coast
	$(PYTHON) pipeline/build_water_hd.py

forest: ## Grow the forests, woods and copses (data/forest/) on the world
	$(PYTHON) pipeline/build_forest.py

farmland: ## Fields, hedges, walls, farmsteads (data/farmland/, data/farm/); after forest, before pasture
	$(PYTHON) pipeline/build_farmland.py

brick: ## Quarries, clay pits, brickworks and land cover for the hills (data/brick/, data/brickworks/); after farmland
	$(PYTHON) pipeline/build_brick.py

carve: ## Dig the quarries and pits into the 5 m height map (safe to re-run); after dem5 and brick
	$(PYTHON) pipeline/carve_brick.py

pasture: ## Walls, barns, huts and fell land cover for the pasture districts (data/pasture/)
	$(PYTHON) pipeline/build_pasture.py

tiles: data ## Build PMTiles into web/public/tiles/ (needs tippecanoe)
	PYTHON=$(PYTHON) bash scripts/build_tiles.sh

routing: ## Build the journey planner's route graph (web/public/tiles/routing.json)
	$(PYTHON) pipeline/build_routing.py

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
