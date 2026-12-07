All work is complete and verified. Final summary:

## Deliverable
**`/app/files/frontier__DCBim__p6_002/submission/model.ifc`** — IFC4 STEP (ISO‑10303‑21), 10 782 bytes, 166 entities, 175 lines.
Structure: 1 `IfcProject` (SI metre), 1 `IfcGeometricRepresentationContext`/`SubContext('Body','Model')`, 1 `IfcSite`, **7 `IfcBuilding`** (one per program item) each with an `IfcArbitraryClosedProfileDef`→`IfcExtrudedAreaSolid` **'Body'/'SweptSolid'** footprint and a `DCD_Layout` pset (LayoutId, LayoutType, Phase, HeightM, GrossFloorAreaM2), **9 `IfcBuildingStorey`** entities (2 per data hall, elevation 0/4.5), and a `DCD_Networks` pset on the site carrying the `json` payload. No BoundingBox; 43 unique 22‑char GUIDs (first char 0–3); extents 280×240 m (parcel 320×280).

| id | type | ph | footprint (m) | area m² | H m | storeys | GFA m² |
|---|---|---|---|---|---|---|---|
| DH_P1 | data_hall | 1 | (80,30)–(170,80) | 4 500 | 9.0 | 2 | 9 000 |
| DH_P2 | data_hall | 2 | (74,205)–(164,255) | 4 500 | 9.0 | 2 | 9 000 |
| SUB | substation | 1 | (192,172)–(262,198) | 1 820 | 6.0 | 1 | 1 820 |
| GEN | generator_yard | 1 | (196,228)–(221,248) | 500 | 3.0 | 1 | 500 |
| CTP | cooling_plant | 1 | (260,240)–(300,260) | 800 | 6.0 | 1 | 800 |
| BRM | berm | 1 | trapezoid 45–158 × 181–204 | 2 107.45 | 8.0 | 1 | 2 107 |
| RET | stormwater_retention | 1 | (20,20)–(78,66), z −0.5…0 | 2 668 | 0 | 1 | 2 668 |

Networks: `RD1` (180,0)→(180,255) 255 m w=8 ph1; `RD2` (180,255)→(255,255) 75 m w=8 ph1; `MV1` ph1 202.68 m; `MV2` ph2 120.83 m. Graph: 9 nodes, 8 typed edges (`utility_feed` POI→SUB via MV1, `power_feed` SUB→DH_P1 via MV1, SUB→DH_P2 via MV2, 5 `vehicle_access` via RD1/RD2).

## Key results / hard constraints (all with margin, independently re‑verified by re‑parsing the IFC)
- Setback ≥18 m (§2.3): min **20.00 m** (CTP) → +2.0 m; DH_P2 25, DH_P1 30, GEN 32, SUB 58 (BRM/RET exempt, 45/20 anyway).
- Wetland ≥8 m (§4.1/4.4): min **10.00 m** (DH_P1→WET1) → +2.0 m; SUB→WET2 12.00, BRM 10.95.
- Roads never cross/enter the buffer: min centreline distance **20.00 m** to each wetland (need 12 = 8+half‑width) → +8.0 m.
- Access: one continuous network from one entrance at **(180,0), 0.0 m from the frontage line** (§8.4); RD1–RD2 join 0.0 m.
- Apparatus access ≤18 m (Sch. C): max **16.0 m** (DH_P2) → 2.0 m; DH_P1 10, SUB 12, GEN 7, CTP 5.
- H‑1 GEN ≥28 m (§3.2 + Sch. B): min **30.00 m** (GEN–SUB) → +2.0 m; DH_P2 32, CTP 39, DH_P1 150.3.
- Height ≤13.8 m (A.4): max **9.0 m** → 4.8 m; F2F 9.0/2 = **4.50 m** ∈[3.2,5.5] (A.5).
- Footprint cap ≤13 529.6 m² (§2.5): **12 120.0 m²** → 1 409.6 m² spare; DH aspect 1.80 ≤2.5; all minimum areas met; GFA 9 000 ≥7 200 (pset 0.0 % error).
- Noise ≤42.35 dB(A) (§5.1): Phase 1 **R1 37.98 / R2 38.58**; full build **R1 38.02 / R2 38.59** → margin **3.76 dB** (worst‑case corner‑source variant 40.16 dB, still 2.19 dB). GEN and CTP are LOS‑blocked at both receptors in both phases (BRM and SUB, 26–67 m of penetration, ray 1–1.8 m below the blocker roof).
- GEN visually screened at both receptors with 1.7 m eye (BRM in Phase 1, DH_P2/SUB at full build); no basin credited (§5.2, A.2).
- Retention ≥11.8 % of impervious (§4.2): need **1 741.7 m²** (roofs 12 120 + paved 2 640 = 14 760) ≤ **2 668 m²** → +926.3 m² (worst‑case counting also passes: 1 990–2 305 m²).
- MV (§6.2/6.3/6.5/8.1/8.3): drawn **323.51 m** ≥ greatest straight‑line 165.24 m; ends 1.41 m from DH_P1 and 2.00 m from DH_P2, passes 1.5 m from SUB; join 0.0 m ≤2; shortest segment 30.5 m ≥0.5; each line ≥ its own endpoint straight‑line (202.7≥189, 120.8≥90.6).
- Design‑to‑cost (§6.4/7.1): total **422.51** ≤473 → **50.49 spare**; Phase 1 **301.68** ≤314 → **12.32 spare**; Phase 1 alone re‑checked compliant (access, noise 37.98/38.58, screening, retention 2 668 ≥1 210.7), no Phase‑2 building in Phase 1, no MV under a different‑phase footprint.

## Governing documents
- `agent_view.json` — site (parcel, frontage edge 0, WET1/WET2 + 8 m buffers, receptors, POI), program, objective, `output_schema`, and `brief_document` **+ Addendum A** (A.4 13.8 m supersedes §2.2's 45 m; A.3/A.5 GFA and storey rules) — sole source of every numeric limit.
- `docs/ifc_contract.md` v1.1 — STEP/IFC4 gates, solid geometry, storey/GFA and semantic gates, psets.
- `docs/example.ifc` — entity‑wiring reference (copied exactly: profile→extrude→shape, storeys, pset types, basin extruded below grade).
- `submission/model.ifc` stub — header/units/project/site skeleton, extended.
- Not binding here and documented as such: §2.1 (no retail), §2.4 (no heritage tree), §4.3 (no watercourse), §4.5 (no FEMA record), §6.1 (no sewer within 60 m, stated in the brief), §7.2 (not a subdivision), Sch. B H‑2/H‑3 (no bulk flammable/compressed gas; §3.2 assigns the diesel yard to H‑1). The program's `DH_P2.count = 2` is a distractor: three 4 500 m² halls (13 500 m² + 3 120 m² other = 16 620 m²) exceed the 13 529.6 m² cap, so the prose's two‑hall program governs.

Deliverables:
/app/files/frontier__DCBim__p6_002/submission/model.ifc (ifc, 11 KB)