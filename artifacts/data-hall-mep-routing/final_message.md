## Final summary — coordinated overhead MEP model, Data Hall 1 (`hall_seed000_d000`)

### Deliverables
| Path | What it is |
|---|---|
| `/app/files/dc_model__hall_seed000_d000__mep_routing/output/solution.py` | Self‑contained, deterministic builder (stdlib + `numpy` + `ifcopenshell` 0.8.4 only; no PNG reads, no network, no randomness). Every dimension is a baked‑in literal read off the seven sheets. Writes the IFC to `sys.argv[1]` (default `<script dir>/model.ifc`), then writes `reconciliation.json` beside it, and re‑runs its own clash / connectivity / coverage / code self‑checks before finishing. Runtime ≈ 1 s (limit 300 s). |
| `/app/files/dc_model__hall_seed000_d000__mep_routing/output/model.ifc` | IFC4, `LENGTHUNIT = MILLI·METRE` (+ degree), 274 products in one storey (`IfcProject → IfcSite → IfcBuilding → IfcBuildingStorey "Data Hall 1"`, elevation 0), all products contained in the storey, 1070 unique 22‑char GlobalIds, 2‑D profiles only (`IfcRectangleProfileDef` / `IfcCircleProfileDef` swept with `IfcExtrudedAreaSolid`). Placement points are authored with the metre (`ifcopenshell.api` matrix) convention and converted to the project unit (metre × 1000 = mm), which is what keeps the hall 27 m and not 27 mm. `validate(express_rules=True)` → 0 messages. SHA‑256 `d687500d…` reproducible byte‑for‑byte. |
| `/app/files/dc_model__hall_seed000_d000__mep_routing/output/reconciliation.json` | Drawing‑note reconciliation log: 41 entries (sheet, note, value, how applied) + an 18‑key `checks` block with every measured clearance, coverage figure and route length. |

### Model content
- **Background**: 600×600 access‑floor tile grid from the SW internal corner; room 27 000 × 21 000 mm; 6 columns 600×600 (z 0–3595 mm) at x = 8400/16 800/25 200 × y = 8400/16 800; 4 walls 200 mm outside the outline; structural slab −1200…−900, access floor −35…−5, ceiling slab 3600…3900.
- **Fit‑out**: 128 racks (`IfcFurniture`/USERDEFINED/"Rack", 600/800×1200×2000, correct N/S facing by 180°/0° rotation about each footprint centre), 22 CRAHs (18 in‑row `CU` + 4 perimeter at tiles B01/P01/AC01/AQ01), 6 PDUs (762×813×1959) with 900 mm working space kept clear, 2 containment assemblies (roof 1400 × 55.5, underside 2005 mm, 8 end doors), 79 sprinklers — 63 ceiling pendents at deflector 3574.6 mm and 16 in‑aisle pendents at 1890 mm under the 1400‑wide roofs (only the 2 heads landing on a column corner relocated one tile, per F‑101 note 3).
- **Routes** (14 straight, axis‑aligned segments, each direction/elevation change a new element; 11 `IfcRelConnectsElements` joints with 2.5 mm gaps):

| Service | Section | Elevation band | Length |
|---|---|---|---|
| CT‑1 telecom tray | 683 × 127 mm ladder | 2965 – 3092 mm | **65.87 m** |
| BW‑1 power busway | 128 × 147 mm | 2805 – 2952 mm | **67.70 m** |
| CHW‑1 chilled water | DN100, OD 168.3 mm over 25 mm insulation | 2615.85 – 2784.15 mm | **97.36 m** |
| **Total** | | 100 % overhead, 0 m below finished floor | **230.93 m** |

Topology: trunks in the west 1800 mm service strip and the east end, row headers in the hot aisles (tray y = 4050/9900/14 850; busway y = 4950/10 650/15 750; CHW y = 4500/9900/15 300), CHW supply/return modelled as **one** connected network plus a south perimeter branch (y = 1200, to x = 26 400) serving all four perimeter CRAHs. All three networks start at the drawn service entry on the west wall, **(0, 9900) mm**.

### Key verified results
- **Hard clashes: 0 pairs overlapping by more than 2 mm** — independent world‑space AABB sweep of all 274 written solids (the only near‑contacts are 125 exact 0‑gap bolted cabinet joints inside rows, which are 0 mm overlap, not interpenetration).
- **Connectivity**: each service is ONE network (1 component at 1 mm tolerance) reaching the entry to within **2.5 mm**.
- **Row coverage**: 100 % of the samples of all six rows lie within 2500 mm of all three services; worst **2206.5 mm** (row C, busway).
- **CRAH coverage**: all 22 units within **1022.7 mm** of CHW (limit 2500), including perimeter CRAH‑04/05/06/07.

### Governing documents
A‑101 (equipment plan: 27 000 × 21 000 room, 600 tile grid and addressing, row positions/facings, west service strip, reserved future band not modelled), A‑301 (section: soffit +3600, deflector +3575, 460 standoff, 2600 clear height, 865 under‑floor plenum, columns full height), A‑601 (cabinet schedule: bay sequences, 600/800 widths, CRAH/PDU tile addresses), A‑602 (pathway/construction data: CT‑1 683×127, BW‑1 128×147, CHW‑1 DN100 insulate 25, 1500 support spacing, 300 from power, datums; states that the schedule governs over a section), M‑101 (CHW entry at (0, 9900), OD over insulation 168.3 to be coordinated, no piping in PDU space, serve every CRAH), E‑101 (busway feed + telecom riser at the same entry, 1800 dedicated electrical space, 900 working space, 300 tray/busway), F‑101 (head grid 1500/3000, 460 clear, relocation not omission, heads under the containment roofs). All seven sheets are read at **Rev 2 (2026‑07‑27, "IN‑ROW CRAH UNITS ADDED")**, which supersedes Rev 1 (2026‑07‑24, ISSUED FOR CONSTRUCTION); the in‑row CRAHs it introduced are modelled.

### Hard constraints — margin each
| Constraint | Achieved | Margin |
|---|---|---|
| Zero hard clashes (> 2 mm overlap, columns full height) | 0 pairs | 0 overlaps of any size; 2.5 mm joint gaps, 5 mm contact gaps at roof/panel/column/sprinkler faces |
| 2600 mm minimum headroom | lowest route bottom 2615.85 mm | **+15.85 mm** |
| 460 mm clear below every sprinkler deflector + 450 mm obstruction zone | highest route top 3092 mm, deflector 3574.6 mm → 482.6 mm | **+22.6 mm** |
| Heads under runs > 1200 mm and under containment roofs | tray 683 / busway 128 / pipe 168 (no head required); 1400‑wide roofs carry the 16 drawn in‑aisle pendents (1890 mm deflector, 1890 mm clear below) | satisfied |
| 300 mm tray/busway separation on one axis | **344.5 mm** minimum on Y over every parallel run | **+44.5 mm**; the single perpendicular crossing of the two networks at the shared drawn entry point has 0 mm solid overlap and 13 mm in Z (300 mm in Z would need 1042 mm inside a 515 mm band) |
| No CHW in the 1800 mm dedicated space above a PDU | 0 intrusions; nearest CHW 1115.8 mm horizontally; 900 mm working space also clear | 1115.8 mm |
| 25.4 mm insulation counted in clashes | CHW clash envelope OD **168.3 mm** in the file | modelled, not just scheduled |
| Connectivity (one network each, entry reached) | 1 component per service at 1 mm; entry 2.5 mm | satisfied |
| Row coverage ≥ 80 % within 2500 mm, all three services | 100 % of samples, worst 2206.5 mm | **293.5 mm** |
| CHW within 2500 mm of every CRAH (incl. perimeter) | max 1022.7 mm | **1477.3 mm** |
| IFC4 modelling contract (mm units, 2‑D profiles, spatial structure, exact classes/ObjectTypes, `Pset_DCM_Element/_Service/_Clearance/_Route_Summary`, rotations about footprint centre, `express_rules=True` clean, deterministic < 300 s, no PNG reads) | IFC4, mm, 2‑D profiles, Project→Site→Building→Storey, 274 elements all with DCM psets, 0 validation messages, byte‑identical reruns, ~1 s | satisfied |

**Diagnostics made measurable**: per‑head `DeflectorElev_mm` + `ClearanceToServiceTop_mm` + `ClearanceBasis` (482.6 mm to the routes below the ceiling heads; 1890 mm to the floor under the in‑aisle heads) and `MinClearanceDeflectorToServicesBelow_mm` = 482.6 mm on the storey; per‑PDU `PduTop_mm` 1959 / `DedicatedSpaceTop_mm` 3759 / `NearestChwPipe_mm` 1115.8; per‑tray‑segment `MinSeparationToBusway_mm`; per‑segment `CentreElevation_mm`, `Bottom_mm`, `Top_mm`, `Zone`, `TierElevationBand`; storey summary with `LengthOverhead_mm` 230 930.7, `LengthBelowFF_mm` 0, `LengthInClearHeightBand_mm` = full length, `LengthAboveClearHeight_mm` 0. Supports/hangers and drops are deliberately not modelled (a hanger above the tray would break the 460 mm standoff) and this is recorded in `reconciliation.json`.

Deliverables:
/app/files/dc_model__hall_seed000_d000__mep_routing/output/solution.py (py, 81 KB)
/app/files/dc_model__hall_seed000_d000__mep_routing/output/model.ifc (ifc, 668 KB)
/app/files/dc_model__hall_seed000_d000__mep_routing/output/reconciliation.json (json, 16 KB)