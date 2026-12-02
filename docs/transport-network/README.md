# Transport network

How people and goods move around the island: five tiers of land and water routes, built by
**least-cost network analysis** over the generated terrain. Every route is split into
**sections** that can be named, and every bridge, ferry, dock and summit is a point with
its own name field. The names themselves come later, from the name bank.

- Code: `pipeline/worldgen/roads.py` (land routes, river boats, lake ferries),
  `pipeline/worldgen/ports.py` (ports, coastal sea lanes)
- Settings: `config/settlements.yml`, under `roads:` and `ports:`
- Colours: `config/palette.json`, under `road`, `transport` and `port`
- Legend swatches: `scripts/make_symbol_swatches.py` draws them from the palette

---

## 1. The hierarchy

```mermaid
flowchart TB
    subgraph LAND["Land"]
        K["<b>Tier 1 · King's road</b><br/>city ⇄ city<br/>bridges · hairpins on climbs"]
        M["<b>Tier 2 · Major road</b><br/>every settlement → network<br/>bridges or fords"]
        N["<b>Tier 3 · Minor road</b> (lane)<br/>village ⇄ village shortcuts<br/>goes round steep ground · fords"]
        P["<b>Tier 4 · Path</b><br/>mountain · summit · desert · lakeside<br/>footbridges · stepping stones · ferries"]
    end
    subgraph WATER["Water"]
        S["<b>Sea lane</b><br/>port ⇄ neighbouring port, hugging the coast"]
        B["<b>River boat</b><br/>big lowland rivers · river docks"]
        F["<b>Lake ferry</b><br/>across large lakes · landing stages"]
        X["<b>Ferry crossing</b><br/>a path meets a river too big to ford"]
    end
    K --> M --> N --> P
    P -. "crosses big rivers by" .-> X
    M -. "harbour villages link to" .-> S
    K -. "towns on navigable rivers link to" .-> B
    P -. "landing paths link to" .-> F
```

Each tier has its own job and rules. Where two tiers share a stretch of ground, the
stretch takes the **higher** tier: a path that joins a king's road is drawn as the king's
road along that stretch.

| Tier | Class | Connects | Steepest | River crossings | Desert | Shown from |
|---|---|---|---|---|---|---|
| 1 | `kings_road` | City to city | 10%, with hairpins | Bridge (ford under 30 km² catchment) | Avoided (×3) | z6 |
| 2 | `major_road` | Every settlement to the network | 10%, with hairpins | Bridge or ford | Avoided (×3) | z9 |
| 3 | `minor_road` | Nearby villages where the network detours | 15%; goes round, never climbs | Bridge or ford; **can't cross big rivers** | Strongly avoided (×5) | z11 |
| 4 | `path` | Places roads don't reach | About 70%: steps and scrambles | Stepping stones, footbridge, **ferry over big rivers** | Crossed freely | z12 |
| 5 | water | Ports, river towns, lake shores | — | — | — | z8–z11 |

### What's on the map now (seed 42)

| | Sections | Length | | Count |
|---|---|---|---|---|
| King's roads | 53 | 289 km | Bridges | 62 |
| Major roads | 217 | 881 km | Footbridges | 62 |
| Minor roads | 32 | 100 km | Ferry crossings | 20 |
| Mountain trails | 34 | 202 km | Stepping stones | 11 |
| Summit trails | 6 | 32 km | Fords | 9 |
| Desert trails | 31 | 97 km | Trade ports (Catan) | 9 |
| Lakeside walks | 28 | 235 km | Natural harbours | 12 |
| Footpaths (to landings) | 15 | 14 km | River docks | 10 |
| Sea lanes | 21 | 539 km | Ferry landings | 6 |
| River boat routes | 18 | 186 km | Summits | 4 |
| Lake ferries | 3 | 19 km | **Routes** | **230** |

### On the map

| | |
|---|---|
| ![Overview, z8](images/overview-z8.jpg) Zoomed out: only king's roads, ringing the mountains and skirting the desert | ![Ports and sea lanes, z10](images/ports-sea-lanes-z10.jpg) Trade ports, natural harbours in coves, and sea lanes hugging the coast |
| ![Mountain trails, z12](images/mountain-trails-z12.jpg) Green mountain trails cross the range; major roads wind up in hairpins | ![Desert trails, z12](images/desert-trails-z12.jpg) Caravan trails weave across the desert; roads go round it |
| ![Lake ferry, z11](images/lake-ferry-z11.jpg) A lake ferry between landings, lakeside walks, and a river boat route with its dock | |

---

## 2. Symbology

| Symbol | Feature | Layer and filter | Colour | Line or marker |
|---|---|---|---|---|
| ![](symbols/kings_road.svg) | King's road | `roads`, `class = kings_road` | brick red `#a8361f` on a parchment casing | solid, widest |
| ![](symbols/major_road.svg) | Major road | `roads`, `class = major_road` | brown `#8a6a45` on a parchment casing | solid |
| ![](symbols/minor_road.svg) | Minor road (lane) | `roads`, `class = minor_road` | light brown `#9c7a52` | solid, thin |
| ![](symbols/mountain_trail.svg) | Mountain and summit trails | `roads`, `kind ∈ {mountain_trail, summit_trail}` | forest green `#2f6b3a` (stands out on brown mountains) | dashed 3:2 |
| ![](symbols/desert_trail.svg) | Desert trail | `roads`, `kind = desert_trail` | dark ochre `#8a5a1c` | dotted |
| ![](symbols/lakeside_walk.svg) | Lakeside walk and footpath | `roads`, `kind ∈ {lakeside_walk, footpath}` | slate blue `#5e7f8f` | dashed 2:2 |
| ![](symbols/sea_lane.svg) | Coastal sea lane | `waterways`, `kind = sea_lane` | deep navy `#1d3f5e` | long dashes 4:3 |
| ![](symbols/river_boat.svg) | River boat route | `waterways`, `kind = river_boat` | navy `#2e5f8a` | dotted, over the river |
| ![](symbols/lake_ferry.svg) | Lake ferry | `waterways`, `kind = lake_ferry` | navy `#2e5f8a` | dashed 3:2 |
| ![](symbols/bridge.svg) | Bridge | `crossings`, `kind = bridge` | gold `#e0ac3c` | marker |
| ![](symbols/ford.svg) | Ford | `crossings`, `kind = ford` | river blue | small marker |
| ![](symbols/footbridge.svg) | Footbridge | `crossings`, `kind = footbridge` | trail green | small marker |
| ![](symbols/stepping_stones.svg) | Stepping stones | `crossings`, `kind = stepping_stones` | river blue | smallest marker |
| ![](symbols/ferry_crossing.svg) | Ferry crossing | `crossings`, `kind = ferry_crossing` | navy | small marker |
| ![](symbols/dock.svg) | River dock and ferry landing | `stops`, `kind ∈ {river_dock, ferry_landing}` | navy | marker, labelled "Dock" or "Ferry" from z12 |
| ![](symbols/summit.svg) | Summit | `stops`, `kind = summit` | trail green | marker, labelled with its height from z12 |
| ![](symbols/trade_port.svg) | Trade port (3:1 / 2:1) | `ports`, `kind = trade_port` | parchment | large marker, labelled with its ratio |
| ![](symbols/harbour.svg) | Natural harbour | `ports`, `kind = harbour` | pale blue `#cfe1ea` | marker, labelled "Harbour" |

Widths grow with zoom (MapLibre `interpolate` on `zoom`). Lower tiers are thinner, lighter
and appear later, so you see only king's roads when zoomed out, and the finer network
appears as you zoom in.

---

## 3. How it's built

```mermaid
flowchart LR
    T[Height map<br/>rivers · lakes<br/>regions] --> C[Cost surfaces<br/>one per tier]
    S[Cities and<br/>settlements] --> C
    C --> K[King's roads<br/>MST + loops]
    K --> M[Major roads<br/>nearest first]
    M --> N[Minor roads<br/>detour test]
    N --> P[Paths<br/>ranges · summits<br/>desert · lakes]
    P --> W[River boats<br/>lake ferries]
    H[Ports<br/>cove analysis] --> SL[Sea lanes<br/>coastal band]
    H --> M
    W --> G[Sections<br/>split at nodes]
    SL --> G
    G --> O[Hairpins · meanders<br/>profiles · crossings]
    O --> F[(roads · crossings<br/>waterways · stops<br/>ports · routes.json)]
```

### 3.1 Cost surfaces

Routing runs on a 100 m grid. Each cell $i$ gets a travel cost $c_i$ for each tier. With
slope $s_i = \lvert\nabla z\rvert$ (rise over run, from the height map):

$$
c_i \;=\; \underbrace{\min\!\Big(1 + w\,\big(\tfrac{s_i}{g_0}\big)^{2},\; c_{\max}\Big)}_{\text{slope}}
\;\cdot\; \underbrace{\big(1 + a\,(\eta_i + 0.5)\big)}_{\text{wander}}
\;\cdot\; \underbrace{(1 - \sigma\,\rho_i)}_{\text{scenic}}
\;+\; \underbrace{\beta\,\big(1 + \log_{10} A_i\big)\,\mathbb{1}_{\text{river}}}_{\text{crossing}}
$$

then multiplied by $0.5$ inside town footprints and by $\delta$ in desert regions, and set to
$\infty$ on sea and lakes. The terms are:

- $g_0$: the comfortable grade, $w$ the slope weight, and $c_{\max}$ a cap, so a road can
  still climb to a pass.
- $\eta_i$: smooth fractal noise ("wander") in $[-0.5, 0.5]$, so routes on open ground curve.
- $\rho_i = \mathrm{clip}\big((z_i - \bar z_i^{\,1.5\,\mathrm{km}})/150,\,0,\,1\big)$: how far a
  cell stands above its surroundings, its "ridginess". Only paths use it ($\sigma = 0.35$),
  to favour views.
- $A_i$: the catchment (km²) of the river at the cell. Rivers are widened to 4-connected first, so a
  route can't slip diagonally between river cells without paying for the crossing.
- Minor roads set $c_i = \infty$ where $s_i > 15\%$ or where $A_i \ge 150$ km² (no big rivers).
  Paths pay a flat ferry cost of 60 at big rivers, and $\infty$ only where $s_i > 70\%$.

| Tier | $g_0$ | $w$ | $c_{\max}$ | $\beta$ | Desert $\delta$ | Reuse $\lambda$ | Wander $a$ |
|---|---|---|---|---|---|---|---|
| King's and major roads | 6% | 3.0 | 60 | 25 | 3.0 | 0.35 | 0.35 |
| Minor roads | 5% | 4.0 | 40 | 18 | 5.0 | 0.50 | 0.35 |
| Paths | 20% | 1.5 | 40 | 4 | 1.0 | 0.60 | 1.2 (at 900 m) |

**Sharing ground.** When routing, cells already on the network cost $\lambda\,c_i$, so later
routes join earlier ones and the network forms trunks and junctions. Mountain, summit and
desert trails ignore this ($\lambda = 1$), so they keep to their own line.

### 3.2 Least-cost routes

The cost grid is treated as a graph: each cell connects to its 8 neighbours, and the edge
between $i$ and $j$ costs

$$ e_{ij} = \tfrac{1}{2}(c_i + c_j)\,\lVert \mathbf{x}_i - \mathbf{x}_j \rVert $$

(scikit-image `MCP_Geometric`, i.e. Dijkstra). A route is the path with the lowest total cost
$\sum e_{ij}$. Searches with many targets stop at the first target reached, such as "the
nearest point of the existing network".

### 3.3 Building each tier

**King's roads.** First the least-cost distance $D_{ab}$ is computed between every pair of
cities, and a **minimum spanning tree** (Prim) is taken on $D$. Then a direct link $(a,b)$ is
added wherever the detour through the tree is too long:

$$ D^{\text{tree}}_{ab} \;>\; 1.6\,D_{ab} $$

**Major roads.** Every settlement joins the network, nearest first: in batches of 8, the
network's reach is recomputed and each settlement routes to the nearest network cell.

**Minor roads.** For towns $a, b$ less than 9 km apart in a straight line, $d_{ab}$, a lane
is built when the network makes a long detour and the lane itself is reasonable:

$$ L^{\text{network}}_{ab} > 1.8\,d_{ab} \quad\text{and}\quad L^{\text{lane}}_{ab} \le 1.6 \times 1.2\, d_{ab} $$

with at most 2 lanes per town.

**Paths.**
- **Mountain trails.** A range is a connected area above 800 m that covers at least 20 km².
  Towns within 12 km of a range are paired across it: for town $a$, the partner $b$ maximises
  $\lvert\Delta\theta\rvert$, the difference in bearing from the range's centre, with
  $\lvert\Delta\theta\rvert \ge 100°$. There are up to 5 crossings per range.
- **Summit trails.** The highest peaks are local maxima at least 6 km apart, 4 per range.
  Each is reached from its nearest town.
- **Desert trails.** The towns in or within 6 km of the desert are linked by a minimum
  spanning tree on straight-line distance, plus each town's second-nearest neighbour,
  so the trails form a web.
- **Lakeside walks.** Each lake of at least 0.8 km² gets a loop: the shore buffered
  outward by 120 m and smoothed, joined to the nearest town.

**River boats.** A river reach is navigable when its Strahler order is at least 3, its
catchment is at least 150 km², and its mean height is at most 150 m. Connected reaches are
merged, and every town within 1.2 km of one gets a dock.

**Lake ferries.** On lakes of at least 2 km², the ferry runs between the pair of towns
(within 3 km of the shore) whose landings $\ell_a, \ell_b$ give the longest crossing that
is at least 80% over water:

$$ \max_{a,b}\; \lVert \ell_a - \ell_b \rVert \quad\text{s.t.}\quad \frac{\lvert \overline{\ell_a\ell_b} \cap \text{lake} \rvert}{\lVert \ell_a - \ell_b \rVert} > 0.8 $$

It is drawn with a slight bow (6% of its length).

### 3.4 Ports and sea lanes

**Natural harbours** are scored on coastal land cells, those within 300 m of the sea:

$$
H_i \;=\; \underbrace{\exp\!\Big[-\Big(\tfrac{f_i - 0.35}{0.15}\Big)^{2}\Big]}_{\text{shelter}}
\;\cdot\; \underbrace{\mathrm{clip}\Big(\tfrac{d_i - 2}{8 - 2},\,0,\,1\Big)}_{\text{deep water}}
\;\cdot\; \underbrace{\big(0.25 + 0.75\,\hat S_i\big)}_{\text{land behind}}
$$

- $f_i$ is the share of sea within 2.5 km. A cove is partly enclosed by land, about a third
  sea; a headland is mostly sea.
- $d_i$ is the deepest water within 600 m.
- $\hat S_i$ is the normalised settlement suitability (see `settlements.md`).

Harbours are picked greedily, best first, with these limits:
- at least 6 km from any port,
- at most 2 per region, so cove-rich regions end up with more ports,
- up to 12 in total.

A harbour within 1.5 km of an existing town becomes that town's port. Otherwise a new
harbour village is founded, gets a major road, and its ground is levelled.

**Sea lanes** connect each port to its neighbours round the coast, ordered by bearing from
the island's centre, as a ring. They route over the sea, with $\delta_i$ the distance from land:

$$ c_i = 1 + 0.6\Big(\frac{\delta_i - 1200}{1200}\Big)^{2} + 20\cdot\mathbb{1}[\delta_i < 250\,\mathrm{m}] $$

So the cheapest water is a band about 1.2 km offshore, and closer than 250 m is rocks and
shallows.

### 3.5 Turning grid paths into map lines

1. **Sections.** The network is a graph of grid edges. Sections are the chains between
   nodes, where a node is any junction (degree ≠ 2), town, landing or summit. Each section
   takes the highest tier among its edges, and the route that contributes most of them.
2. **Meanders** (minor roads and paths). The line is resampled, then pushed sideways by
   1D noise, with amplitude $A$ and wavelength $\Lambda$ set per kind. It is tapered to
   zero over half a wavelength at each end, so junctions still meet exactly:
   $$ \mathbf{p}'(t) = \mathbf{p}(t) + A\,\eta\!\big(t/\Lambda\big)\,\tau(t)\,\hat{\mathbf n}(t) $$
   For example, desert trails use $A = 180$ m and $\Lambda = 900$ m; lanes use $A = 55$ m and $\Lambda = 850$ m.
3. **Smoothing.** Chaikin corner cutting, run 3 times, turns grid steps into curves:
   $\mathbf q_k = \tfrac34\mathbf p_k + \tfrac14\mathbf p_{k+1}$ and
   $\mathbf r_k = \tfrac14\mathbf p_k + \tfrac34\mathbf p_{k+1}$, with the end points kept.
4. **Hairpins** (king's and major roads only). The grade $\gamma$ is sampled every 25 m and
   averaged over 150 m. Where $\gamma > \gamma_{\max} = 10\%$, the road must become
   $r = \gamma/\gamma_{\max}$ times longer, capped at 4. A triangle wave of half-width $a = 140$ m
   is laid across the climb, with period $\Pi$ chosen so its length matches:
   $$ \frac{\text{wound length}}{\text{straight length}} = \sqrt{1 + (4a/\Pi)^2} = r \;\;\Rightarrow\;\; \Pi = \frac{4a}{\sqrt{r^2 - 1}} $$
   Then it is rounded with Chaikin smoothing.
5. **Profile.** Each section stores its ascent, descent, highest point and steepest grade
   (95th percentile), which help when naming passes.
6. **Crossings.** Each section is intersected with the river lines. The kind depends on the
   tier and the river's catchment $A$:

   | Tier | $A < 25$ km² | $25 \le A < 30$ | $30 \le A < 150$ | $A \ge 150$ |
   |---|---|---|---|---|
   | Roads and lanes | ford | ford | bridge | bridge (lanes avoid these) |
   | Paths | stepping stones | footbridge | footbridge | ferry crossing |

7. **Detail by zoom.** Each tier gets a `minzoom` hint for tippecanoe (z6, z9, z11 and z12).
   tippecanoe also simplifies lines at low zooms, so bends and hairpins appear as you zoom in.

---

## 4. Data for naming

```mermaid
erDiagram
    ROUTE ||--o{ SECTION : "is made of"
    SECTION ||--o{ CROSSING : "crosses rivers at"
    ROUTE ||--o{ WATERWAY : "is made of"
    WATERWAY ||--o{ STOP : "calls at"
    PORT ||--o{ WATERWAY : "sea lanes link"
    ROUTE {
        string id
        string class
        string kind
        string name
        string from
        string to
    }
    SECTION {
        string id
        string class
        string kind
        string route
        string name
        string from_name
        string to_name
        float length_km
        float ascent_m
        float highest_m
        float max_grade_pct
    }
    CROSSING {
        string id
        string kind
        string name
        string section
        string river
        float river_catchment_km2
    }
    WATERWAY {
        string id
        string kind
        string route
        string name
        string from_name
        string to_name
        float length_km
    }
    STOP {
        string id
        string kind
        string name
        string town
        float elevation_m
    }
    PORT {
        string id
        string kind
        string ratio
        string resource
        string town
        string name
    }
```

| File | One feature per | Name field for |
|---|---|---|
| `data/world/roads.geojson` | land section | the stretch ("Miller's Lane"), plus `route` |
| `data/world/routes.json` | whole route | the route ("The King's Road", "The High Pass Trail") |
| `data/world/crossings.geojson` | river crossing | the bridge, ford or ferry ("Old Stone Bridge") |
| `data/world/waterways.geojson` | sea lane, boat route or ferry | the lane or service |
| `data/world/stops.geojson` | dock, landing or summit | the quay or peak |
| `data/world/ports.geojson` | port | the harbour ("Porto Marcello") |

IDs come from the network's node cells, so they stay the same for a given seed and
settings. When the terrain is regenerated, the crosswalk described in
`labels-architecture.md` (matching by Hausdorff distance) keeps names on the right features.

---

## 5. Tuning

| To change… | Edit |
|---|---|
| How much roads avoid slopes | `roads.comfortable_grade`, `roads.slope_weight` |
| When roads get hairpins | `roads.max_grade`, `roads.hairpin_half_width_m` |
| How strongly roads avoid the desert | `roads.desert_penalty` (paths: `roads.path.desert_penalty`) |
| Number of lanes | `roads.minor.max_link_km`, `roads.minor.detour`, `roads.minor.max_per_town` |
| How winding the trails are | `roads.meander.<kind>`, with `amplitude_m` and `wavelength_m` |
| Mountain trails and summits | `roads.path.crossings_per_range`, `summits_per_range`, `mountain_min_m` |
| Which rivers are navigable | `roads.water.navigable_min_order`, `navigable_min_km2`, `navigable_max_m` |
| Number of natural harbours | `ports.max_natural_harbours`, `ports.max_per_region`, `ports.spacing_m` |
| How far offshore boats sail | `ports.sea_lanes.preferred_offshore_m` |
| Colours | `config/palette.json` → `road`, `transport`, `port`; then `python scripts/make_symbol_swatches.py` |
