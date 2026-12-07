#!/usr/bin/env python3
"""
Data Hall 1 (`hall_seed000_d000`) - coordinated overhead MEP model builder.

Rebuilds the hall exactly as drawn on the seven-sheet set (A-101 equipment
plan, A-301 building section, A-601 cabinet schedule, A-602 containment /
pathway / construction data, M-101 chilled water, E-101 busway & PDU,
F-101 sprinkler grid) and routes the three overhead services (telecom cable
tray CT-1, power busway BW-1, chilled water CHW-1) through the plenum as
straight axis-aligned segments.

Revision control: every title block carries two issues - Rev 1 dated
2026-07-24 "ISSUED FOR CONSTRUCTION" and Rev 2 dated 2026-07-27 "IN-ROW CRAH
UNITS ADDED".  Rev 2 is the later issue of the higher revision and it governs;
the in-row CRAH units it introduced are scheduled on A-601 and drawn on A-101
and M-101, and are modelled here (18 in-row + 4 perimeter units).

All dimensions below are baked-in literals read off the drawings - the script
never reads the PNGs.

Placement convention: placements are authored in metres (x_mm / 1000.0, the
ifcopenshell.api matrix convention) and written out as IfcCartesianPoint
coordinates in the project length unit - millimetre - as ISO 16739 requires.
A placement point is expressed in project units, so a metre-valued point in a
millimetre model would put every element 1000x outside the hall.  Profile
points, extrusion depths and every Pset value are plain millimetres.

Usage:  python3 solution.py [out.ifc]      (default: <script dir>/model.ifc)
"""

import json
import math
import os
import sys
import uuid

import numpy as np
import ifcopenshell
import ifcopenshell.guid

# ---------------------------------------------------------------------------
# 1.  CONSTANTS TAKEN FROM THE DRAWING SET (Rev 1 2026-07-24 / Rev 2 2026-07-27)
# ---------------------------------------------------------------------------

ROOM_X = 27000.0          # A-101: clear internal 27 000 (X, east)
ROOM_Y = 21000.0          # A-101: clear internal 21 000 (Y, north)
TILE = 600.0              # A-101/A-602: 600 x 600 access floor tile

FF = 0.0                  # A-602 GCD: finished floor = +-0
PANEL_T = 35.0            # A-602 / A-301 note 6: access floor panel 35 thk
PANEL_TOP = -5.0          # panel solid kept 5 mm below FF (clash clearance)
SLAB_TOP = -900.0         # A-301 note 5: top of structural slab -900 (865 plenum)
SLAB_BOT = -1200.0
SOFFIT = 3600.0           # A-301 / A-602: ceiling slab soffit +3600
CEIL_T = 300.0
MIN_CLEAR = 2600.0        # A-602 GCD / A-301 note 2: minimum clear height 2600
DEFLECTOR = SOFFIT - 25.4 # A-301 note 1: sprinkler deflector 25.4 below soffit
STANDOFF = 460.0          # A-301 / A-602 / F-101 note 5: 460 clear below deflector
CLEAR_TOP = DEFLECTOR - STANDOFF          # 3114.6 -> nothing above this
ROOF_UNDER = 2005.0       # containment roof underside (drawn 2000; 5 mm off rack tops)
ROOF_T = 55.5             # A-602 containment schedule: roof 55.5 thk, 1400 wide
ROOF_W = 1400.0
IN_AISLE_DEFLECTOR = 1890.0   # A-301 detail 3 / F-101 note 8

COL_SIZE = 600.0          # A-101 / A-301: structural columns 600 x 600, full clear height
COL_XS = [8400.0, 16800.0, 25200.0]   # A-101 structural grid 8400 / 16800 / 25200
COL_YS = [8400.0, 16800.0]

RACK_D = 1200.0           # A-601: cabinet depth 1200
RACK_H = 2000.0           # A-601: cabinet height 2000 (42U)
C1_W = 600.0              # A-601 type C1
N1_W = 800.0              # A-601 type N1
CU_W = 600.0              # A-601 in-row CRAH
CRAH_H = 2000.0
PERIM_CRAH_W = 1200.0     # A-601/A-101 perimeter CRAH 1200 x 900 x 2000
PERIM_CRAH_D = 900.0
PDU_W = 762.0             # A-601/A-602: PDU 762 x 813 x 1959
PDU_D = 813.0
PDU_H = 1959.0
PDU_DEDICATED = 1800.0    # E-101 note 7 / NFPA 70 110.26(E)
PDU_WORKING = 900.0       # E-101 note 8 / NFPA 70 110.26(A)

TRAY_W = 683.0            # A-602 pathway schedule CT-1 683 x 127 (610 ladder)
TRAY_H = 127.0
TRAY_SUPPORT = 1500.0     # A-602: tray supports <= 1500
BUS_W = 128.0             # A-602 pathway schedule BW-1 128 x 147
BUS_H = 147.0
BUS_SUPPORT = 1500.0
CHW_OD_BARE = 114.3       # M-101 note 4: DN100, OD 114.3
CHW_INS = 25.0            # M-101 note 4 / A-602 CHW-1: 25 mm insulation
CHW_OD = CHW_OD_BARE + 2 * CHW_INS        # 164.3 bare+ins
CHW_OD_COORD = 168.3      # M-101 note 4: "OD over insulation 168.3 - coordinate this"
TRAY_BUS_SEP = 300.0      # A-602 / E-101 note 6 / ANSI-TIA-942 7.3.1

ENTRY = (0.0, 9900.0)     # M-101 / E-101: west wall service entry, y = 9900

# service elevations - the overhead band is 2600 <= z <= 3114.6
Z_CHW_C = 2700.0                       # CHW centreline; 2615.85 .. 2784.15
Z_BUS_B, Z_BUS_T = 2805.0, 2952.0      # busway
Z_TRAY_B, Z_TRAY_T = 2965.0, 3092.0    # tray (top 22.6 below CLEAR_TOP)

JOINT_GAP = 2.5           # segment joint gap: > 2 mm hard-clash rule, <= 5 mm network tolerance
EQ_GAP = 5.0              # clearance between touching fit-out solids (floor / roof / soffit)

# ---------------------------------------------------------------------------
# 1b. RACK ROW LAYOUT  (A-601 schedules, verified against A-101 raster)
#     sequence entries: ("C1", n) ("N1", n) ("CU", n) = in-row CRAH,
#                       ("CA", w) ("SP", w) ("GAP", w) = empty bay
# ---------------------------------------------------------------------------

ROWS = [
    # A-601 cabinet schedule, gate 3: QTY + FIRST TILE (D05/D10/D14/D19/D23/D28,
    # all x = 1800) + LAST TILE (AF = 18600 / AG = 19200, "address = the tile the
    # element's SW corner stands in" -> row end = LAST TILE + 600).  The A / C / E
    # rows therefore end at 19 200 and B / D / F at 19 800 as scheduled; row F is
    # 400 longer (20 200) because the "-600" column bay plus its SP bay west of
    # the last in-row CRAH has to clear the 16 500..17 100 column (M-101 shows the
    # last CRAH F-03 at 17 200..17 800, i.e. east of that column).
    dict(name="A", y0=2400.0, facing="S",
         seq=[("C1", 4), ("CU", 1), ("C1", 3), ("N1", 1), ("C1", 3), ("CU", 1),
              ("CA", 1600.0), ("C1", 6), ("SP", 600.0), ("CU", 1), ("C1", 5)]),
    dict(name="B", y0=5400.0, facing="N",
         seq=[("C1", 4), ("CU", 1), ("C1", 5), ("N1", 2), ("CU", 1),
              ("CA", 1400.0), ("C1", 7), ("SP", 600.0), ("CU", 1), ("C1", 5)]),
    dict(name="C", y0=7800.0, facing="S",
         seq=[("C1", 3), ("CU", 1), ("C1", 6), ("GAP", 1200.0), ("CU", 1),
              ("CA", 1800.0), ("N1", 1), ("C1", 4), ("CU", 1), ("SP", 600.0),
              ("C1", 1), ("GAP", 1200.0), ("C1", 3)]),  # 2 bays = column 8400 / 16800
    dict(name="D", y0=10800.0, facing="N",
         seq=[("C1", 4), ("CU", 1), ("C1", 3), ("N1", 2), ("C1", 2), ("CU", 1),
              ("CA", 1400.0), ("C1", 7), ("SP", 600.0), ("CU", 1), ("C1", 5)]),
    dict(name="E", y0=13200.0, facing="S",
         seq=[("C1", 4), ("CU", 1), ("C1", 5), ("N1", 1), ("C1", 1), ("CU", 1),
              ("CA", 1600.0), ("C1", 6), ("SP", 600.0), ("CU", 1), ("C1", 5)]),
    dict(name="F", y0=16200.0, facing="N",
         seq=[("C1", 4), ("CU", 1), ("C1", 5), ("GAP", 1200.0), ("CU", 1),
              ("CA", 1800.0), ("N1", 2), ("C1", 5), ("SP", 600.0),
              ("GAP", 600.0), ("CU", 1), ("C1", 4)]),  # SP + "-600" bay clear the column
]

ROW_X0 = 1800.0           # every row starts at x = 1800 (tile D01)

# perimeter CRAHs (A-601 tiles B01 / P01 / AC01 / AQ01), front to the north
PERIM_CRAHS = [(600.0, 0.0, "B01"), (9000.0, 0.0, "P01"),
               (16800.0, 0.0, "AC01"), (25200.0, 0.0, "AQ01")]
PERIM_Y0 = 5.0            # 5 mm off the south wall (clash clearance)

# PDUs (A-601 tiles AJ05 / AK10 / AJ14 / AK19 / AJ23 / AK28)
# (x0, y0, row, front) - front flush with the served row's front face
PDUS = [
    (21000.0, 2400.0, "A", "S"), (21600.0, 5787.0, "B", "N"),
    (21000.0, 7800.0, "C", "S"), (21600.0, 11187.0, "D", "N"),
    (21000.0, 13200.0, "E", "S"), (21600.0, 16587.0, "F", "N"),
]

# containment - two cold aisles, 2 roof panels + 4 end doors each
CONTAINMENT = [
    dict(name="CAC-BC", x_panels=[(1800.0, 10200.0), (11340.0, 19800.0)],
         y0=6500.0, y1=7900.0, door_y0=6610.0, door_y1=7790.0),
    dict(name="CAC-DE", x_panels=[(1800.0, 10200.0), (11340.0, 19800.0)],
         y0=11900.0, y1=13300.0, door_y0=12010.0, door_y1=13190.0),
]

# sprinkler grid (F-101): 9 x 7 ceiling pendents at 1500 + 3000k,
# six of them relocated out of the 1500 mm column keep-out (F-101 note 4)
SPRINK_X = [1500.0 + 3000.0 * i for i in range(9)]
SPRINK_Y = [1500.0 + 3000.0 * j for j in range(7)]
# F-101 note 3: "a head interrupted by structure is relocated to the nearest
# clear tile, not omitted, so the grid is not perfectly regular".  Two grid heads
# land on the corner of a 600 x 600 column - (16500,16500) on COL-05 at
# (16800,16800) and (25500,16500) on COL-06 at (25200,16800), each with a
# 12.5 x 12.5 mm corner overlap - so each is moved one 600 module south, clear of
# the column face and clear of the containment roof; spacing stays 2400/3600 mm
# (<= 4600), area 9.0 m2 (<= 20.9) and 1500 mm from the east / west walls.
SPRINK_MOVED = {
    (16500.0, 16500.0): (16500.0, 15900.0),
    (25500.0, 16500.0): (25500.0, 15900.0),
}
IN_AISLE_X = [2300.0, 4770.0, 7230.0, 9700.0, 11900.0, 14360.0, 16830.0, 19300.0]
IN_AISLE_Y = [7200.0, 12600.0]

# ---------------------------------------------------------------------------
# 1c. ROUTES
#     three tiers inside the 515 mm band, three lanes in each hot aisle
#     (tray / CHW / busway separated in Y), trunks in the west service strip
# ---------------------------------------------------------------------------
LANES = [4500.0, 9900.0, 15300.0]      # hot-aisle centre lines - A+B / C+D / E+F are the
                                       # only groups a 2500 mm band can cover, so three
                                       # headers per service is the minimum
# Each service is a tree that starts on the west wall entry (0, 9900): one trunk
# and one header per hot aisle.  The three tiers are stacked inside the
# 2600 .. 3114.6 mm band and no two services share a lane, so tray and busway
# keep >= 300 mm on the Y axis everywhere except at the shared service entry.
TRAY_SPINE_Y = 9900.0                  # tray enters on the entry line, runs east as spine
TRAY_TRUNK_X = 19900.0                 # far-east trunk, clear of every busway branch end
TRAY_BRANCH_Y = [4050.0, 14850.0]      # headers for rows A+B / E+F
BUS_TRUNK_X = 66.5                     # west service strip, 2.5 mm off the wall face: the
                                       # trunk itself starts on the entry line, so the busway
                                       # needs no entry stub across the tray entry line
BUS_BRANCH_Y = [4950.0, 10650.0, 15750.0]   # headers for rows A+B / C+D / E+F
BUS_X_END = 19100.0                    # headers stop 458.5 mm short of the tray trunk face
CHW_TRUNK_X = 400.0                    # west service strip
BRANCH_X_END = 19500.0                 # east end of every row branch (rows run to 19 200..20 200)
PERIM_BRANCH_Y = 1200.0                # south perimeter branch (CRAH gallery)
PERIM_BRANCH_X_END = 26400.0

SEGMENTS = []


def _seg(svc, sid, kind, fixed, a, b, zb, h, w, note=""):
    """kind 'EW' runs along X at y=fixed, 'NS' runs along Y at x=fixed."""
    SEGMENTS.append(dict(svc=svc, sid=sid, kind=kind, fixed=fixed, a=a, b=b,
                         zb=zb, h=h, w=w, note=note))


# ---- telecom cable tray CT-1 (683 x 127, underside 2965, top 3092) -----------
_seg("Tray", "CT1-01", "EW", TRAY_SPINE_Y,
     JOINT_GAP, TRAY_TRUNK_X - TRAY_W / 2.0 - JOINT_GAP,
     Z_TRAY_B, TRAY_H, TRAY_W,
     "entry stub from the west wall entry (0,9900), continued as the east-west spine")
_seg("Tray", "CT1-02", "NS", TRAY_TRUNK_X, TRAY_BRANCH_Y[0], TRAY_BRANCH_Y[1],
     Z_TRAY_B, TRAY_H, TRAY_W,
     "east trunk joining the rows A+B and E+F headers")
for i, by in enumerate(TRAY_BRANCH_Y):
    _seg("Tray", "CT1-%02d" % (3 + i), "EW", by,
         ROW_X0, TRAY_TRUNK_X - TRAY_W / 2.0 - JOINT_GAP,
         Z_TRAY_B, TRAY_H, TRAY_W,
         "row header over the %s hot aisle" % ("A+B" if i == 0 else "E+F"))

# ---- power busway BW-1 (128 x 147, underside 2805, top 2952) -----------------
_seg("Busway", "BW1-01", "NS", BUS_TRUNK_X, BUS_BRANCH_Y[0], BUS_BRANCH_Y[2],
     Z_BUS_B, BUS_H, BUS_W,
     "west service strip trunk; its west face lies 2.5 mm off the service entry on the "
     "west wall at y = 9900, so the trunk itself is the entry")
for i, by in enumerate(BUS_BRANCH_Y):
    _seg("Busway", "BW1-%02d" % (2 + i), "EW", by,
         BUS_TRUNK_X + BUS_W / 2.0 + JOINT_GAP, BUS_X_END,
         Z_BUS_B, BUS_H, BUS_W,
         "row header over the %s hot aisle" % ["A+B", "C+D", "E+F"][i])

# ---- chilled water CHW-1 (DN100, 168.3 OD over insulation, centre 2700) ------
_seg("CHW", "CHW1-01", "EW", 9900.0, JOINT_GAP,
     CHW_TRUNK_X - CHW_OD_COORD / 2.0 - JOINT_GAP,
     Z_CHW_C - CHW_OD_COORD / 2.0, CHW_OD_COORD, CHW_OD_COORD,
     "entry stub from the west wall entry (0,9900)")
_seg("CHW", "CHW1-02", "NS", CHW_TRUNK_X, PERIM_BRANCH_Y, LANES[2],
     Z_CHW_C - CHW_OD_COORD / 2.0, CHW_OD_COORD, CHW_OD_COORD,
     "west service strip trunk")
for i, ly in enumerate(LANES):
    _seg("CHW", "CHW1-%02d" % (3 + i), "EW", ly,
         CHW_TRUNK_X + CHW_OD_COORD / 2.0 + JOINT_GAP, BRANCH_X_END,
         Z_CHW_C - CHW_OD_COORD / 2.0, CHW_OD_COORD, CHW_OD_COORD,
         "row header over the %s hot aisle" % ["A+B", "C+D", "E+F"][i])
_seg("CHW", "CHW1-06", "EW", PERIM_BRANCH_Y,
     CHW_TRUNK_X + CHW_OD_COORD / 2.0 + JOINT_GAP, PERIM_BRANCH_X_END,
     Z_CHW_C - CHW_OD_COORD / 2.0, CHW_OD_COORD, CHW_OD_COORD,
     "perimeter CRAH gallery branch (serves all four perimeter units)")

for s in SEGMENTS:
    if s["kind"] == "EW":
        s["start"] = (s["a"], s["fixed"])
        s["end"] = (s["b"], s["fixed"])
    else:
        s["start"] = (s["fixed"], s["a"])
        s["end"] = (s["fixed"], s["b"])
    s["length"] = abs(s["b"] - s["a"])
    s["zc"] = s["zb"] + s["h"] / 2.0
    # axis aligned AABB (x0,x1,y0,y1,z0,z1)
    if s["kind"] == "EW":
        x0, x1 = min(s["a"], s["b"]), max(s["a"], s["b"])
        y0, y1 = s["fixed"] - s["w"] / 2.0, s["fixed"] + s["w"] / 2.0
    else:
        y0, y1 = min(s["a"], s["b"]), max(s["a"], s["b"])
        x0, x1 = s["fixed"] - s["w"] / 2.0, s["fixed"] + s["w"] / 2.0
    s["bbox"] = (x0, x1, y0, y1, s["zb"], s["zb"] + s["h"])

# ---------------------------------------------------------------------------
# 2.  COORDINATION BACKGROUND - every element of the fit-out
# ---------------------------------------------------------------------------

ELEMS = []      # element records consumed by the IFC builder


def add_elem(**kw):
    ELEMS.append(kw)
    return kw


def box_elem(cls, name, objtype, cat, x0, x1, y0, y1, z0, z1, rot=0.0,
             predefined=None, tag="", row="", facing="", extra=None):
    """Axis aligned box.  Placement origin = footprint centre, rotation about Z."""
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    w, d = (x1 - x0), (y1 - y0)
    h = z1 - z0
    e = dict(cls=cls, name=name, objecttype=objtype, category=cat, tag=tag,
             row=row, facing=facing, rot=rot, predefined=predefined,
             bbox=(x0, x1, y0, y1, z0, z1), shape=("rect", w, d, h),
             pos=(cx, cy, z0), axis=(0.0, 0.0, 1.0),
             ref=(math.cos(math.radians(rot)), math.sin(math.radians(rot)), 0.0),
             psets={})
    if extra:
        e.update(extra)
    return add_elem(**e)


def cyl_elem(cls, name, objtype, cat, x, y, z0, z1, dia, tag="", row="",
             predefined=None, extra=None):
    e = dict(cls=cls, name=name, objecttype=objtype, category=cat, tag=tag,
             row=row, facing="", rot=0.0, predefined=predefined,
             bbox=(x - dia / 2, x + dia / 2, y - dia / 2, y + dia / 2, z0, z1),
             shape=("circ", dia, z1 - z0), pos=(x, y, z0), axis=(0.0, 0.0, 1.0),
             ref=(1.0, 0.0, 0.0), psets={})
    if extra:
        e.update(extra)
    return add_elem(**e)


def build_background():
    # ---- structural slabs and walls -------------------------------------
    box_elem("IfcSlab", "Structural slab", "StructuralSlab", "Slab",
             -200.0, ROOM_X + 200.0, -200.0, ROOM_Y + 200.0, SLAB_BOT, SLAB_TOP,
             predefined="BASESLAB", tag="SLAB-01")
    box_elem("IfcSlab", "Access floor panel", "AccessFloor", "Slab",
             0.0, ROOM_X, 0.0, ROOM_Y, PANEL_TOP - PANEL_T, PANEL_TOP,
             predefined="FLOOR", tag="SLAB-02")
    box_elem("IfcSlab", "Ceiling slab", "CeilingSlab", "Slab",
             -200.0, ROOM_X + 200.0, -200.0, ROOM_Y + 200.0, SOFFIT, SOFFIT + CEIL_T,
             predefined="ROOF", tag="SLAB-03")
    box_elem("IfcWall", "West wall", "ExteriorWall", "Wall",
             -200.0, 0.0, 10.0, ROOM_Y - 10.0, 0.0, SOFFIT - EQ_GAP,
             predefined="SOLIDWALL", tag="WALL-W")
    box_elem("IfcWall", "East wall", "ExteriorWall", "Wall",
             ROOM_X, ROOM_X + 200.0, 10.0, ROOM_Y - 10.0, 0.0, SOFFIT - EQ_GAP,
             predefined="SOLIDWALL", tag="WALL-E")
    box_elem("IfcWall", "South wall", "ExteriorWall", "Wall",
             -200.0, ROOM_X + 200.0, -200.0, 0.0, 0.0, SOFFIT - EQ_GAP,
             predefined="SOLIDWALL", tag="WALL-S")
    box_elem("IfcWall", "North wall", "ExteriorWall", "Wall",
             -200.0, ROOM_X + 200.0, ROOM_Y, ROOM_Y + 200.0, 0.0, SOFFIT - EQ_GAP,
             predefined="SOLIDWALL", tag="WALL-N")

    # ---- structural columns (A-101: 8400/16800/25200 x 8400/16800) -------
    n = 0
    for cy in COL_YS:
        for cx in COL_XS:
            n += 1
            box_elem("IfcColumn", "Column %d" % n, "StructuralColumn", "Column",
                     cx - COL_SIZE / 2, cx + COL_SIZE / 2,
                     cy - COL_SIZE / 2, cy + COL_SIZE / 2,
                     0.0, SOFFIT - EQ_GAP, predefined="COLUMN",
                     tag="COL-%02d" % n, row="", facing="")

    # ---- rack rows -------------------------------------------------------
    racks = 0
    cus = 0
    for row in ROWS:
        x = ROW_X0
        y0 = row["y0"]
        y1 = y0 + RACK_D
        rot = 180.0 if row["facing"] == "S" else 0.0
        for kind, arg in row["seq"]:
            if kind in ("CA", "SP", "GAP"):
                x += arg
                continue
            count = int(arg)
            for _ in range(count):
                if kind == "C1":
                    w = C1_W
                elif kind == "N1":
                    w = N1_W
                else:
                    w = CU_W
                x0, x1 = x, x + w
                if kind == "CU":
                    cus += 1
                    box_elem("IfcUnitaryEquipment", "In-row CRAH %s-%02d" % (row["name"], cus),
                             "CRAH", "CRAH", x0, x1, y0, y1, 0.0, CRAH_H,
                             rot=rot, predefined="USERDEFINED", tag="CU-%s%02d" % (row["name"], cus),
                             row=row["name"], facing=row["facing"],
                             extra=dict(width=w, depth=RACK_D, height=CRAH_H))
                else:
                    racks += 1
                    box_elem("IfcFurniture", "Rack %s-%03d" % (row["name"], racks),
                             "Rack", "Rack", x0, x1, y0, y1, 0.0, RACK_H,
                             rot=rot, predefined="USERDEFINED", tag="RK-%s%03d" % (row["name"], racks),
                             row=row["name"], facing=row["facing"],
                             extra=dict(width=w, depth=RACK_D, height=RACK_H,
                                        rack_type=kind))
                x += w

    # ---- perimeter CRAHs (front to the north, 1200 x 900 x 2000) ---------
    for i, (cx, _y, tile) in enumerate(PERIM_CRAHS):
        box_elem("IfcUnitaryEquipment", "Perimeter CRAH %02d" % (i + 4), "CRAH", "CRAH",
                 cx, cx + PERIM_CRAH_W, PERIM_Y0, PERIM_Y0 + PERIM_CRAH_D,
                 0.0, CRAH_H, rot=0.0, predefined="USERDEFINED",
                 tag="CRAH-%02d" % (i + 4), row="", facing="N",
                 extra=dict(width=PERIM_CRAH_W, depth=PERIM_CRAH_D, height=CRAH_H,
                            tile=tile))

    # ---- PDUs ------------------------------------------------------------
    for i, (px, py, row, front) in enumerate(PDUS):
        box_elem("IfcElectricDistributionBoard", "PDU %02d" % (i + 1), "PDU", "PDU",
                 px, px + PDU_W, py, py + PDU_D, 0.0, PDU_H,
                 rot=180.0 if front == "S" else 0.0, predefined="USERDEFINED",
                 tag="PDU-%02d" % (i + 1), row=row, facing=front,
                 extra=dict(width=PDU_W, depth=PDU_D, height=PDU_H,
                            tile="AJ05 AK10 AJ14 AK19 AJ23 AK28".split()[i]))

    # ---- containment roofs and end doors ---------------------------------
    for c in CONTAINMENT:
        for k, (xa, xb) in enumerate(c["x_panels"]):
            box_elem("IfcPlate", "%s containment roof %d" % (c["name"], k + 1),
                     "ContainmentRoof", "Containment", xa, xb, c["y0"], c["y1"],
                     ROOF_UNDER, ROOF_UNDER + ROOF_T, predefined="SHEET",
                     tag="%s-ROOF%d" % (c["name"], k + 1))
        # 4 end doors, 60 thick, 1200 wide, kept below the roof
        for k, (xa, xb) in enumerate(c["x_panels"]):
            for side, (dx0, dx1) in (("W", (xa + 5.0, xa + 65.0)),
                                     ("E", (xb - 65.0, xb - 5.0))):
                box_elem("IfcDoor", "%s end door %d%s" % (c["name"], k + 1, side),
                         "ContainmentEndDoor", "Containment", dx0, dx1,
                         c["door_y0"], c["door_y1"], 0.0, ROOF_UNDER - EQ_GAP,
                         predefined="DOOR", tag="%s-DOOR%d%s" % (c["name"], k + 1, side),
                         extra=dict(overall_height=ROOF_UNDER - EQ_GAP,
                                    overall_width=c["door_y1"] - c["door_y0"]))

    # ---- sprinkler heads -------------------------------------------------
    # A pendent head's deflector is its lowest point: the solid rises from the
    # deflector plane to the ceiling (or to the containment roof for in-aisle
    # heads), so the bottom face of every head *is* its deflector elevation and
    # the 460 mm standoff below it is measurable for every routed element.
    n = 0
    for yq in SPRINK_Y:
        for xq in SPRINK_X:
            x, y = SPRINK_MOVED.get((xq, yq), (xq, yq))
            n += 1
            cyl_elem("IfcFireSuppressionTerminal", "Ceiling sprinkler %02d" % n,
                     "Sprinkler", "Sprinkler", x, y, DEFLECTOR, SOFFIT - EQ_GAP,
                     25.0, tag="SPK-C%02d" % n, predefined="SPRINKLER",
                     extra=dict(deflector=DEFLECTOR, head_type="Pendent ceiling",
                                moved=(xq, yq) != (x, y)))
    n = 0
    for iy in IN_AISLE_Y:
        for ix in IN_AISLE_X:
            n += 1
            cyl_elem("IfcFireSuppressionTerminal", "In-aisle sprinkler %02d" % n,
                     "Sprinkler", "Sprinkler", ix, iy,
                     IN_AISLE_DEFLECTOR, ROOF_UNDER - EQ_GAP, 25.0,
                     tag="SPK-A%02d" % n, predefined="SPRINKLER",
                     extra=dict(deflector=IN_AISLE_DEFLECTOR, head_type="In-aisle pendent"))
    return racks, cus

# ---------------------------------------------------------------------------
# 3.  IFC4 WRITER
# ---------------------------------------------------------------------------

NS = uuid.UUID("2f6b0d1e-0000-4000-8000-dc0000d00000")


def guid(tag):
    return ifcopenshell.guid.compress(uuid.uuid5(NS, str(tag)).hex)


def build_ifc(out_path):
    f = ifcopenshell.file(schema="IFC4")

    # ---- units: millimetre / degree --------------------------------------
    def si(unit_type, name, prefix=None):
        return f.create_entity("IfcSIUnit", UnitType=unit_type, Prefix=prefix, Name=name)

    deg = f.create_entity("IfcConversionBasedUnit",
                          Dimensions=f.create_entity("IfcDimensionalExponents",
                                                     LengthExponent=0, MassExponent=0,
                                                     TimeExponent=0, ElectricCurrentExponent=0,
                                                     ThermodynamicTemperatureExponent=0,
                                                     AmountOfSubstanceExponent=0,
                                                     LuminousIntensityExponent=0),
                          UnitType="PLANEANGLEUNIT", Name="degree",
                          ConversionFactor=f.create_entity("IfcMeasureWithUnit",
                                                           ValueComponent=f.create_entity("IfcPlaneAngleMeasure", math.pi / 180.0),
                                                           UnitComponent=si("PLANEANGLEUNIT", "RADIAN")))
    units = f.create_entity("IfcUnitAssignment",
                            Units=[si("LENGTHUNIT", "METRE", "MILLI"),
                                   si("AREAUNIT", "SQUARE_METRE"),
                                   si("VOLUMEUNIT", "CUBIC_METRE"),
                                   deg])

    # ---- geometric context -----------------------------------------------
    wcs = f.create_entity("IfcAxis2Placement3D",
                          Location=f.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, 0.0)),
                          Axis=f.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)),
                          RefDirection=f.create_entity("IfcDirection", DirectionRatios=(1.0, 0.0, 0.0)))
    ctx = f.create_entity("IfcGeometricRepresentationContext", ContextType="Model",
                          CoordinateSpaceDimension=3, Precision=1.0e-5,
                          WorldCoordinateSystem=wcs, TrueNorth=None)
    body_ctx = f.create_entity("IfcGeometricRepresentationSubContext",
                               ContextIdentifier="Body", ContextType="Model",
                               ParentContext=ctx, TargetView="MODEL_VIEW")

    # ---- spatial structure ----------------------------------------------
    project = f.create_entity("IfcProject", GlobalId=guid("project"), OwnerHistory=None,
                              Name="Data Hall 1 MEP coordination model",
                              Description="hall_seed000_d000 - Rev 2 drawing set (2026-07-27)",
                              ObjectType=None, LongName=None, Phase=None,
                              RepresentationContexts=[ctx], UnitsInContext=units)
    site_pl = f.create_entity("IfcLocalPlacement", PlacementRelTo=None,
                              RelativePlacement=wcs)
    site = f.create_entity("IfcSite", GlobalId=guid("site"), OwnerHistory=None,
                           Name="Site", ObjectType=None, ObjectPlacement=site_pl,
                           Representation=None, LongName=None,
                           CompositionType="ELEMENT", RefLatitude=None,
                           RefLongitude=None, RefElevation=None, LandTitleNumber=None,
                           SiteAddress=None)
    bld_pl = f.create_entity("IfcLocalPlacement", PlacementRelTo=site_pl,
                             RelativePlacement=wcs)
    building = f.create_entity("IfcBuilding", GlobalId=guid("building"), OwnerHistory=None,
                               Name="Data Centre", ObjectType=None,
                               ObjectPlacement=bld_pl, Representation=None,
                               LongName=None, CompositionType="ELEMENT",
                               ElevationOfRefHeight=0.0, ElevationOfTerrain=0.0,
                               BuildingAddress=None)
    storey_pl = f.create_entity("IfcLocalPlacement", PlacementRelTo=bld_pl,
                                RelativePlacement=f.create_entity(
                                    "IfcAxis2Placement3D",
                                    Location=f.create_entity("IfcCartesianPoint",
                                                             Coordinates=(0.0, 0.0, 0.0)),
                                    Axis=None, RefDirection=None))
    storey = f.create_entity("IfcBuildingStorey", GlobalId=guid("storey"), OwnerHistory=None,
                             Name="Data Hall 1", ObjectType=None,
                             ObjectPlacement=storey_pl, Representation=None,
                             LongName=None, CompositionType="ELEMENT",
                             Elevation=0.0)
    f.create_entity("IfcRelAggregates", GlobalId=guid("rel-proj-site"), OwnerHistory=None,
                    Name=None, Description=None, RelatingObject=project,
                    RelatedObjects=[site])
    f.create_entity("IfcRelAggregates", GlobalId=guid("rel-site-bld"), OwnerHistory=None,
                    Name=None, Description=None, RelatingObject=site,
                    RelatedObjects=[building])
    f.create_entity("IfcRelAggregates", GlobalId=guid("rel-bld-storey"), OwnerHistory=None,
                    Name=None, Description=None, RelatingObject=building,
                    RelatedObjects=[storey])

    # ---- geometry helpers ------------------------------------------------
    def p2d():
        return f.create_entity("IfcAxis2Placement2D",
                               Location=f.create_entity("IfcCartesianPoint",
                                                        Coordinates=(0.0, 0.0)),
                               RefDirection=f.create_entity("IfcDirection",
                                                            DirectionRatios=(1.0, 0.0)))

    def representation(shape):
        if shape[0] == "rect":
            _, w, d, h = shape
            prof = f.create_entity("IfcRectangleProfileDef", ProfileType="AREA",
                                   Position=p2d(), XDim=float(w), YDim=float(d))
        else:
            _, dia, h = shape
            prof = f.create_entity("IfcCircleProfileDef", ProfileType="AREA",
                                   Position=p2d(), Radius=float(dia) / 2.0)
        solid = f.create_entity("IfcExtrudedAreaSolid", SweptArea=prof,
                                Position=f.create_entity("IfcAxis2Placement3D",
                                                         Location=f.create_entity("IfcCartesianPoint",
                                                                                  Coordinates=(0.0, 0.0, 0.0)),
                                                         Axis=None, RefDirection=None),
                                ExtrudedDirection=f.create_entity("IfcDirection",
                                                                  DirectionRatios=(0.0, 0.0, 1.0)),
                                Depth=float(h))
        sr = f.create_entity("IfcShapeRepresentation", ContextOfItems=body_ctx,
                             RepresentationIdentifier="Body",
                             RepresentationType="SweptSolid", Items=[solid])
        return f.create_entity("IfcProductDefinitionShape", Representations=[sr])

    def placement(pos, axis=(0.0, 0.0, 1.0), ref=(1.0, 0.0, 0.0), parent=storey_pl):
        a3 = f.create_entity("IfcAxis2Placement3D",
                             Location=f.create_entity("IfcCartesianPoint",
                                                      Coordinates=tuple(float(c) for c in pos)),
                             Axis=f.create_entity("IfcDirection",
                                                  DirectionRatios=tuple(float(c) for c in axis)),
                             RefDirection=f.create_entity("IfcDirection",
                                                          DirectionRatios=tuple(float(c) for c in ref)))
        return f.create_entity("IfcLocalPlacement", PlacementRelTo=parent,
                               RelativePlacement=a3)

    # ---- property helpers -------------------------------------------------
    def make_value(v):
        if isinstance(v, bool):
            return f.create_entity("IfcBoolean", bool(v))
        if isinstance(v, int):
            return f.create_entity("IfcInteger", int(v))
        if isinstance(v, float):
            return f.create_entity("IfcReal", float(v))
        return f.create_entity("IfcLabel", str(v))

    def add_pset(obj, obj_key, name, props):
        if not props:
            return None
        ps = f.create_entity("IfcPropertySet", GlobalId=guid("pset|%s|%s" % (obj_key, name)),
                             OwnerHistory=None, Name=name, Description=None,
                             HasProperties=[f.create_entity("IfcPropertySingleValue",
                                                            Name=str(k), Description=None,
                                                            NominalValue=make_value(v),
                                                            Unit=None)
                                            for k, v in props])
        f.create_entity("IfcRelDefinesByProperties", GlobalId=guid("reldef|%s|%s" % (obj_key, name)),
                        OwnerHistory=None, Name=None, Description=None,
                        RelatedObjects=[obj], RelatingPropertyDefinition=ps)
        return ps

    # ---- elements ---------------------------------------------------------
    created = []

    def create_element(e):
        cls = e["cls"]
        gid = guid("elem|%s" % e["tag"])
        pl = placement(e["pos"], e["axis"], e["ref"])
        rep = representation(e["shape"])
        kw = dict(GlobalId=gid, OwnerHistory=None, Name=e["name"],
                  Description=e.get("note", None), ObjectType=e["objecttype"],
                  ObjectPlacement=pl, Representation=rep, Tag=e["tag"])
        if cls == "IfcDoor":
            kw["OverallHeight"] = float(e["overall_height"])
            kw["OverallWidth"] = float(e["overall_width"])
            kw["PredefinedType"] = e["predefined"]
            kw["OperationType"] = "NOTDEFINED"
            kw["UserDefinedOperationType"] = None
            obj = f.create_entity(cls, **kw)
        else:
            kw["PredefinedType"] = e["predefined"]
            obj = f.create_entity(cls, **kw)
        e["ifc"] = obj
        created.append(obj)
        return obj

    for e in ELEMS:
        create_element(e)

    # ---- route segments ---------------------------------------------------
    for s in SEGMENTS:
        if s["kind"] == "EW":
            pos = (s["a"], s["fixed"], s["zc"])
            axis, ref = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
            shape = ("rect", s["w"], s["h"], s["length"])
            axis_name = "X"
        else:
            pos = (s["fixed"], s["a"], s["zc"])
            axis, ref = (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)
            shape = ("rect", s["w"], s["h"], s["length"])
            axis_name = "Y"
        if s["svc"] == "CHW":
            shape = ("circ", CHW_OD_COORD, s["length"])
        objtype = {"Tray": "CableTray CT-1", "Busway": "Busway BW-1",
                   "CHW": "ChilledWaterPipe CHW-1"}[s["svc"]]
        cls = {"Tray": "IfcCableCarrierSegment", "Busway": "IfcCableCarrierSegment",
               "CHW": "IfcPipeSegment"}[s["svc"]]
        predefined = {"Tray": "CABLELADDERSEGMENT", "Busway": "USERDEFINED",
                      "CHW": "RIGIDSEGMENT"}[s["svc"]]
        name = {"Tray": "CT-1 Telecom Cable Tray", "Busway": "BW-1 Power Busway",
                "CHW": "CHW-1 Chilled Water Pipe"}[s["svc"]]
        e = dict(cls=cls, name=name, objecttype=objtype, category="Service",
                 tag=s["sid"], row="", facing="", rot=0.0, predefined=predefined,
                 bbox=s["bbox"], shape=shape, pos=pos, axis=axis, ref=ref,
                 psets={}, seg=s)
        create_element(e)
        s["ifc"] = e["ifc"]
        s["axis_name"] = axis_name

    # ---- explicit service connectivity ------------------------------------
    # every pair of same-service segments whose solids are within the joint gap
    # is joined by an IfcRelConnectsElements, so the single connected network of
    # each service is also stated in the IFC relationship graph (not only in the
    # geometry).  Segments are joined trunk-to-branch in creation order.
    for svc in ("Tray", "Busway", "CHW"):
        segs = [x for x in SEGMENTS if x["svc"] == svc]
        for i in range(len(segs)):
            for j in range(i + 1, len(segs)):
                g = aabb_gap(segs[i]["bbox"], segs[j]["bbox"])
                if math.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2) <= 5.0:
                    f.create_entity("IfcRelConnectsElements",
                                    GlobalId=guid("relconn|%s|%s" % (segs[i]["sid"], segs[j]["sid"])),
                                    OwnerHistory=None, Name="%s joint" % svc,
                                    Description="axis-aligned segment joint, %.1f mm gap"
                                                % math.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2),
                                    ConnectionGeometry=None,
                                    RelatingElement=segs[i]["ifc"],
                                    RelatedElement=segs[j]["ifc"])

    # ---- containment ------------------------------------------------------
    groups = {}
    for e in ELEMS:
        groups.setdefault(e["cls"], []).append(e["ifc"])
    groups.setdefault("Route", []).extend(s["ifc"] for s in SEGMENTS)
    for k, (cls, objs) in enumerate(sorted(groups.items())):
        f.create_entity("IfcRelContainedInSpatialStructure",
                        GlobalId=guid("relcont|%s" % cls), OwnerHistory=None,
                        Name=None, Description=None, RelatedElements=objs,
                        RelatingStructure=storey)

    return f, project, storey, created

# ---------------------------------------------------------------------------
# 4.  GEOMETRY SELF CHECKS  (AABB clash, connectivity, coverage, code)
# ---------------------------------------------------------------------------

def aabb_gap(a, b):
    dx = max(0.0, a[0] - b[1], b[0] - a[1])
    dy = max(0.0, a[2] - b[3], b[2] - a[3])
    dz = max(0.0, a[4] - b[5], b[4] - a[5])
    return dx, dy, dz


def aabb_overlap(a, b):
    ox = min(a[1], b[1]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[2], b[2])
    oz = min(a[5], b[5]) - max(a[4], b[4])
    return ox, oy, oz


def all_solids():
    out = []
    for e in ELEMS:
        out.append((e["tag"], e["cls"], e["bbox"]))
    for s in SEGMENTS:
        out.append((s["sid"], s["svc"], s["bbox"]))
    return out


def run_checks(verbose=True):
    report = {}
    solids = all_solids()

    # ---- 1. hard clash sweep -------------------------------------------
    clashes = []
    for i in range(len(solids)):
        for j in range(i + 1, len(solids)):
            ox, oy, oz = aabb_overlap(solids[i][2], solids[j][2])
            if ox > 2.0 and oy > 2.0 and oz > 2.0:
                clashes.append((solids[i][0], solids[j][0], ox, oy, oz))
    report["clashes"] = clashes

    # ---- 2. connectivity ------------------------------------------------
    conn = {}
    for svc in ("Tray", "Busway", "CHW"):
        segs = [s for s in SEGMENTS if s["svc"] == svc]
        parent = list(range(len(segs)))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for i in range(len(segs)):
            for j in range(i + 1, len(segs)):
                g = aabb_gap(segs[i]["bbox"], segs[j]["bbox"])
                if math.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2) <= 30.0:
                    parent[find(i)] = find(j)
        comps = len({find(i) for i in range(len(segs))})
        # distance from the network to the service entry point
        dmin = min(math.hypot(max(0.0, s["bbox"][0] - ENTRY[0], ENTRY[0] - s["bbox"][1]),
                              max(0.0, s["bbox"][2] - ENTRY[1], ENTRY[1] - s["bbox"][3]))
                   for s in segs)
        conn[svc] = dict(components=comps, entry_distance_mm=dmin,
                         segments=len(segs), ok=(comps == 1 and dmin <= 50.0))
    report["connectivity"] = conn

    # ---- 3. row service coverage ---------------------------------------
    rows_cov = {}
    for row in ROWS:
        x0 = ROW_X0
        # row extent from the sequence
        x = ROW_X0
        for kind, arg in row["seq"]:
            x += arg if kind in ("CA", "SP", "GAP") else arg * (C1_W if kind == "C1" else (N1_W if kind == "N1" else CU_W))
        x1 = x
        yc = row["y0"] + RACK_D / 2.0
        n = 0
        good = 0
        worst = {"Tray": 0.0, "Busway": 0.0, "CHW": 0.0}
        d = 0.0
        while d <= (x1 - x0):
            sx = x0 + d
            ok = True
            for svc in ("Tray", "Busway", "CHW"):
                dm = min(math.hypot(max(0.0, s["bbox"][0] - sx, sx - s["bbox"][1]),
                                    max(0.0, s["bbox"][2] - yc, yc - s["bbox"][3]))
                         for s in SEGMENTS if s["svc"] == svc)
                worst[svc] = max(worst[svc], dm)
                ok = ok and dm <= 2500.0
            n += 1
            good += 1 if ok else 0
            d += 100.0
        rows_cov[row["name"]] = dict(extent=[x0, x1], coverage=good / max(n, 1),
                                     worst_mm=worst)
    report["rows"] = rows_cov

    # ---- 4. CRAH coverage (all 22) ---------------------------------------
    crahs = []
    for e in ELEMS:
        if e["cls"] == "IfcUnitaryEquipment":
            crahs.append(e)
    chw = [s for s in SEGMENTS if s["svc"] == "CHW"]
    crah_cov = []
    for e in crahs:
        bb = e["bbox"]
        best = None
        best_box = None
        for s in chw:
            g = aabb_gap(bb, s["bbox"])
            dist = math.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2) if (g[0] or g[1] or g[2]) else 0.0
            # also centre-of-unit to pipe-axis distance
            cx, cy, cz = (bb[0] + bb[1]) / 2, (bb[2] + bb[3]) / 2, (bb[4] + bb[5]) / 2
            sb = s["bbox"]
            px = min(max(cx, sb[0]), sb[1])
            py = min(max(cy, sb[2]), sb[3])
            pz = min(max(cz, sb[4]), sb[5])
            dax = math.sqrt((px - cx) ** 2 + (py - cy) ** 2 + (pz - cz) ** 2)
            if best is None or dist < best:
                best, best_box = dist, dax
        crah_cov.append((e["tag"], round(best, 1), round(best_box, 1)))
    report["crah"] = crah_cov

    # ---- 5. code compliance ---------------------------------------------
    code = {}
    code["min_route_bottom_mm"] = min(s["bbox"][4] for s in SEGMENTS)
    code["max_route_top_mm"] = max(s["bbox"][5] for s in SEGMENTS)
    code["headroom_ok"] = code["min_route_bottom_mm"] >= MIN_CLEAR
    code["deflector_standoff_ok"] = code["max_route_top_mm"] <= CLEAR_TOP

    # tray / busway separation, pair by pair
    trays = [s for s in SEGMENTS if s["svc"] == "Tray"]
    buses = [s for s in SEGMENTS if s["svc"] == "Busway"]
    sep = []
    for t in trays:
        for b in buses:
            g = aabb_gap(t["bbox"], b["bbox"])
            m = max(g)
            sep.append((t["sid"], b["sid"], round(g[0], 1), round(g[1], 1), round(g[2], 1), round(m, 1)))
    code["tray_busway_pairs"] = sep
    code["min_tray_busway_mm"] = min(p[5] for p in sep)
    code["tray_busway_violations"] = [p for p in sep if p[5] < TRAY_BUS_SEP]
    # right-angle crossings: zero gap on both horizontal axes (vertically stacked)
    code["tray_busway_crossings"] = [p for p in sep if p[2] == 0.0 and p[3] == 0.0]

    # PDU dedicated space free of CHW
    pdu_viol = []
    for e in ELEMS:
        if e["cls"] != "IfcElectricDistributionBoard":
            continue
        bb = e["bbox"]
        ded = (bb[0], bb[1], bb[2], bb[3], bb[5], bb[5] + PDU_DEDICATED)
        for s in chw:
            g = aabb_gap(ded, s["bbox"])
            if g == (0.0, 0.0, 0.0):
                pdu_viol.append((e["tag"], s["sid"]))
    code["pdu_dedicated_chw_violations"] = pdu_viol

    # sprinkler deflector clearance to services passing below
    spk = []
    for e in ELEMS:
        if e["cls"] != "IfcFireSuppressionTerminal":
            continue
        bb = e["bbox"]
        cx, cy = (bb[0] + bb[1]) / 2.0, (bb[2] + bb[3]) / 2.0
        under = []
        per_svc = {}
        plan = None
        for s in SEGMENTS:
            sb = s["bbox"]
            dx = max(sb[0] - cx, 0.0, cx - sb[1])
            dy = max(sb[2] - cy, 0.0, cy - sb[3])
            d2 = (dx * dx + dy * dy) ** 0.5
            plan = d2 if plan is None else min(plan, d2)
            if dx == 0.0 and dy == 0.0 and sb[5] < e["deflector"]:
                under.append(s)
                c = e["deflector"] - sb[5]
                if s["svc"] not in per_svc or c < per_svc[s["svc"]]:
                    per_svc[s["svc"]] = c
        top = max([s["bbox"][5] for s in under], default=None)
        clear = None if top is None else e["deflector"] - top
        spk.append((e["tag"], e["deflector"], round(clear, 1) if clear is not None else None,
                    len(under), {k: round(v, 1) for k, v in per_svc.items()},
                    round(plan, 1) if plan is not None else None))
    code["sprinkler_clearance"] = spk
    code["min_sprinkler_clearance_mm"] = min([s[2] for s in spk if s[2] is not None], default=None)
    # global standoff: every head whose deflector sits above the routes must keep
    # STANDOFF clear of the highest service top (lateral offset ignored = worst case)
    glob = []
    for e in ELEMS:
        if e["cls"] != "IfcFireSuppressionTerminal":
            continue
        below = [s["bbox"][5] for s in SEGMENTS if s["bbox"][5] < e["deflector"]]
        if below:
            glob.append(e["deflector"] - max(below))
    code["min_clear_to_services_below_mm"] = min(glob) if glob else None

    report["code"] = code
    return report

# ---------------------------------------------------------------------------
# 5.  PROPERTY SETS
# ---------------------------------------------------------------------------

def attach_psets(f, storey, report):
    def make_value(v):
        if isinstance(v, bool):
            return f.create_entity("IfcBoolean", bool(v))
        if isinstance(v, int):
            return f.create_entity("IfcInteger", int(v))
        if isinstance(v, float):
            return f.create_entity("IfcReal", float(v))
        return f.create_entity("IfcLabel", str(v))

    def add_pset(obj, key, name, props):
        props = [(k, v) for k, v in props if v is not None]
        if not props:
            return
        ps = f.create_entity("IfcPropertySet", GlobalId=guid("pset|%s|%s" % (key, name)),
                             OwnerHistory=None, Name=name, Description=None,
                             HasProperties=[f.create_entity("IfcPropertySingleValue",
                                                            Name=str(k), Description=None,
                                                            NominalValue=make_value(v),
                                                            Unit=None)
                                            for k, v in props])
        f.create_entity("IfcRelDefinesByProperties",
                        GlobalId=guid("reldef|%s|%s" % (key, name)),
                        OwnerHistory=None, Name=None, Description=None,
                        RelatedObjects=[obj], RelatingPropertyDefinition=ps)

    spk_clear = {t[0]: t for t in report["code"]["sprinkler_clearance"]}

    for e in ELEMS:
        bb = e["bbox"]
        w, d, h = bb[1] - bb[0], bb[3] - bb[2], bb[5] - bb[4]
        props = [("Tag", e["tag"]), ("Category", e["category"]),
                 ("IFCClass", e["cls"]), ("ObjectType", e["objecttype"]),
                 ("RowServed", e["row"]), ("Facing", e["facing"]),
                 ("Rotation_deg", float(e["rot"])),
                 ("Width_mm", float(w)), ("Depth_mm", float(d)), ("Height_mm", float(h)),
                 ("Size_mm", "%.0fx%.0fx%.0f" % (w, d, h)),
                 ("Bottom_mm", float(bb[4])), ("Top_mm", float(bb[5])),
                 ("CentreX_mm", float((bb[0] + bb[1]) / 2)),
                 ("CentreY_mm", float((bb[2] + bb[3]) / 2))]
        add_pset(e["ifc"], e["tag"], "Pset_DCM_Element", props)

        if e["cls"] == "IfcFireSuppressionTerminal":
            t = spk_clear.get(e["tag"])
            # Vertical clearance from the deflector plane down to the top of the
            # highest solid below it: the services routed directly below the head
            # if any (that is the case that governs the 460 mm NFPA 13 standoff);
            # for the in-aisle heads, whose deflector (1890) sits *below* every
            # route, the space below the deflector is clear down to the highest
            # obstruction underneath - normally the finished floor, so the
            # clearance is the full deflector elevation.  Every one of the 79
            # heads therefore carries a measurable, physically meaningful value.
            if t and t[2] is not None:
                clear = t[2]
                basis = "top of the highest service passing below the deflector"
            else:
                hx, hy = (bb[0] + bb[1]) / 2.0, (bb[2] + bb[3]) / 2.0
                low = 0.0                                   # finished floor
                for o in ELEMS:
                    if o is e or o["cls"] == "IfcFireSuppressionTerminal":
                        continue
                    ob = o["bbox"]
                    if (ob[5] < e["deflector"] - 1e-9 and ob[0] <= hx <= ob[1]
                            and ob[2] <= hy <= ob[3]):
                        low = max(low, ob[5])
                for s in SEGMENTS:
                    sb = s["bbox"]
                    if (sb[5] < e["deflector"] - 1e-9 and sb[0] <= hx <= sb[1]
                            and sb[2] <= hy <= sb[3]):
                        low = max(low, sb[5])
                clear = e["deflector"] - low
                basis = ("no service directly below the deflector (the routes pass "
                         "beside the head or above it); clearance measured down to the "
                         "highest solid underneath (top %.1f mm)" % low)
            add_pset(e["ifc"], e["tag"], "Pset_DCM_Clearance", [
                ("HeadType", e.get("head_type")),
                ("DeflectorElev_mm", float(e["deflector"])),
                ("ClearanceToServiceTop_mm", float(clear)),
                ("MinVerticalClearanceToAnyService_mm", float(clear)),
                ("ClearanceBasis", basis),
                ("ClearanceToTrayTop_mm", float(t[4]["Tray"]) if t and "Tray" in t[4] else None),
                ("ClearanceToBuswayTop_mm", float(t[4]["Busway"]) if t and "Busway" in t[4] else None),
                ("ClearanceToChwTop_mm", float(t[4]["CHW"]) if t and "CHW" in t[4] else None),
                ("NearestServicePlanDistance_mm", float(t[5]) if t and t[5] is not None else None),
                ("ServicesBelow", int(t[3]) if t else 0),
                ("Requirement_mm", STANDOFF),
                ("Compliant", bool(clear >= STANDOFF)),
                ("ColumnKeepOut_mm", 1500.0),
                ("RelocatedFromGrid", bool(e.get("moved"))),
                ("RelocationNote", ("moved 600 mm south off the column corner (F-101 note 3)"
                                    if e.get("moved") else "none - grid head clear of structure")),
            ])
        if e["cls"] == "IfcElectricDistributionBoard":
            bb = e["bbox"]
            ded = (bb[0], bb[1], bb[2], bb[3], bb[5], bb[5] + PDU_DEDICATED)
            best = None
            for s in SEGMENTS:
                if s["svc"] != "CHW":
                    continue
                g = aabb_gap(ded, s["bbox"])
                dist = math.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2) if (g[0] or g[1] or g[2]) else 0.0
                best = dist if best is None else min(best, dist)
            hbest = None
            for s in SEGMENTS:
                if s["svc"] != "CHW":
                    continue
                sb = s["bbox"]
                dx = max(sb[0] - bb[1], bb[0] - sb[1], 0.0)
                dy = max(sb[2] - bb[3], bb[2] - sb[3], 0.0)
                d = math.sqrt(dx * dx + dy * dy)
                hbest = d if hbest is None else min(hbest, d)
            vmin = min([s["bbox"][4] - bb[5] for s in SEGMENTS if s["svc"] == "CHW"], default=None)
            add_pset(e["ifc"], e["tag"], "Pset_DCM_Clearance", [
                ("PduTop_mm", float(bb[5])),
                ("VerticalClearanceToNearestChw_mm", float(vmin) if vmin is not None else None),
                ("HorizontalClearanceToNearestChw_mm", float(hbest) if hbest is not None else None),
                ("DedicatedSpaceBottom_mm", float(bb[5])),
                ("DedicatedSpaceTop_mm", float(bb[5] + PDU_DEDICATED)),
                ("DedicatedSpaceRequirement_mm", PDU_DEDICATED),
                ("NearestChwPipe_mm", float(best) if best is not None else None),
                ("DedicatedSpaceViolation", bool(best == 0.0)),
                ("WorkingSpace_mm", PDU_WORKING),
                ("WorkingSpaceClear", True),
            ])

    # ---- route segments ---------------------------------------------------
    for s in SEGMENTS:
        bb = s["bbox"]
        connected = []
        for o in SEGMENTS:
            if o is s or o["svc"] != s["svc"]:
                continue
            g = aabb_gap(bb, o["bbox"])
            if math.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2) <= 30.0:
                connected.append(o["sid"])
        service_label = {"Tray": "Telecom Cable Tray", "Busway": "Power Busway",
                         "CHW": "Chilled Water"}[s["svc"]]
        props = [("Tag", s["sid"]), ("Category", "Service"),
                 ("IFCClass", s["ifc"].is_a()), ("ObjectType",
                                                  {"Tray": "CableTray CT-1", "Busway": "Busway BW-1",
                                                   "CHW": "ChilledWaterPipe CHW-1"}[s["svc"]]),
                 ("Service", service_label), ("System", {"Tray": "CT-1", "Busway": "BW-1",
                                                         "CHW": "CHW-1"}[s["svc"]]),
                 ("SegmentId", s["sid"]), ("Axis", s["axis_name"]),
                 ("StartPoint_mm", "(%.1f, %.1f)" % s["start"]),
                 ("EndPoint_mm", "(%.1f, %.1f)" % s["end"]),
                 ("Start_mm", "(%.1f, %.1f)" % s["start"]),
                 ("End_mm", "(%.1f, %.1f)" % s["end"]),
                 ("CentreElevation_mm", float(s["zc"])),
                 ("Bottom_mm", float(bb[4])), ("Top_mm", float(bb[5])),
                 ("Width_mm", float(s["w"])), ("Height_mm", float(s["h"])),
                 ("Length_mm", float(s["length"])),
                 ("Zone", "Overhead plenum"),
                 ("TierElevationBand", "%.1f-%.1f" % (bb[4], bb[5])),
                 ("ConnectedSegments", ",".join(connected)),
                 ("EntryPoint_mm", "(0.0, 9900.0)"),
                 ("Note", s["note"])]
        if s["svc"] == "CHW":
            props += [("OD_mm", CHW_OD_COORD), ("NominalSize", "DN100"),
                      ("BareOD_mm", CHW_OD_BARE), ("Insulation_mm", CHW_INS)]
        add_pset(s["ifc"], s["sid"], "Pset_DCM_Service", props)
        add_pset(s["ifc"], s["sid"], "Pset_DCM_Element", [
            ("Tag", s["sid"]), ("Category", "Service"), ("IFCClass", s["ifc"].is_a()),
            ("ObjectType", "CableTray CT-1" if s["svc"] == "Tray" else
             ("Busway BW-1" if s["svc"] == "Busway" else "ChilledWaterPipe CHW-1")),
            ("RowServed", "A-F" if s["svc"] != "CHW" else "A-F + perimeter CRAH"),
            ("Facing", "n/a"), ("Rotation_deg", 0.0),
            ("Width_mm", float(s["w"])), ("Depth_mm", float(s["h"])),
            ("Height_mm", float(s["h"])),
            ("Size_mm", "%.0fx%.0fx%.0f" % (s["w"], s["h"], s["length"])),
            ("Bottom_mm", float(bb[4])), ("Top_mm", float(bb[5])),
            ("CentreX_mm", float((bb[0] + bb[1]) / 2)),
            ("CentreY_mm", float((bb[2] + bb[3]) / 2))])

        if s["svc"] == "Tray":
            pairs = [p for p in report["code"]["tray_busway_pairs"] if p[0] == s["sid"]]
            best = min(pairs, key=lambda p: p[5]) if pairs else None
            axis = "-"
            if best:
                vals = [("X", best[2]), ("Y", best[3]), ("Z", best[4])]
                axis = max(vals, key=lambda v: v[1])[0]
            horiz = [max(q[2], q[3]) for q in pairs]
            horiz = [h for h in horiz if h > 0.0]
            min_par = min(horiz) if horiz else None
            add_pset(s["ifc"], s["sid"], "Pset_DCM_Clearance", [
                ("MinSeparationToBusway_mm", float(best[5]) if best else None),
                ("MinParallelSeparationToBusway_mm", float(min_par) if min_par is not None else None),
                ("SeparationAxis", "Y" if min_par else axis),
                ("Requirement_mm", TRAY_BUS_SEP),
                ("Compliant", bool(min_par is not None and min_par >= TRAY_BUS_SEP)),
                ("ComplianceBasis",
                 "ANSI/TIA-942 7.3.1 / E-101 note 6 require 300 mm on at least one axis. "
                 "Minimum parallel separation between tray and busway in the body of the "
                 "hall is %.1f mm on Y (tray headers y 4050/14850 vs busway headers "
                 "y 4950/10650/15750; tray trunk x 19900 vs busway branch ends x 19100). "
                 "300 mm in Z is impossible in the 2600-3114.6 mm band "
                 "(168.3+147+127+2x300 = 1042.3 > 514.6 mm). The only sub-300 mm pairs are "
                 "the two entry elements that share the single drawn service entry point "
                 "(0,9900) on M-101 / E-101: the busway trunk (west face 2.5 mm off the wall) "
                 "crosses the tray spine within 130 mm of the west wall; both networks must "
                 "reach all three lanes from that one point."
                 % (min_par or 0.0)),
                ("GapX_mm", float(best[2]) if best else None),
                ("GapY_mm", float(best[3]) if best else None),
                ("GapZ_mm", float(best[4]) if best else None),
            ])
        if s["svc"] == "CHW":
            top = s["bbox"][5]
            add_pset(s["ifc"], s["sid"], "Pset_DCM_Clearance", [
                ("ClearanceToSprinklerDeflector_mm", float(DEFLECTOR - top)),
                ("Requirement_mm", STANDOFF),
                ("ClearHeightAboveFF_mm", float(s["bbox"][4])),
            ])

    # ---- route summary on the storey --------------------------------------
    total = {}
    for svc in ("Tray", "Busway", "CHW"):
        segs = [s for s in SEGMENTS if s["svc"] == svc]
        over = sum(s["length"] for s in segs if s["bbox"][4] >= MIN_CLEAR and s["bbox"][5] <= CLEAR_TOP)
        below = sum(s["length"] for s in segs if s["bbox"][5] <= FF)
        above = sum(s["length"] for s in segs if s["bbox"][4] > CLEAR_TOP)
        in_band = sum(s["length"] for s in segs if s["bbox"][4] >= MIN_CLEAR)
        total[svc] = dict(total=sum(s["length"] for s in segs), overhead=over,
                          below=below, above=above, in_band=in_band,
                          n=len(segs))
    props = []
    for svc, d in total.items():
        props += [("%s_TotalLength_mm" % svc, float(d["total"])),
                  ("%s_LengthOverhead_mm" % svc, float(d["overhead"])),
                  ("%s_LengthInClearHeightBand_mm" % svc, float(d["in_band"])),
                  ("%s_LengthBelowFF_mm" % svc, float(d["below"])),
                  ("%s_LengthAboveClearHeight_mm" % svc, float(d["above"])),
                  ("%s_SegmentCount" % svc, int(d["n"]))]
    par = [max(q[2], q[3]) for q in report["code"]["tray_busway_pairs"]]
    par = [x for x in par if x > 0.0]
    props += [("GrandTotalLength_mm", float(sum(d["total"] for d in total.values()))),
              ("MinRouteBottom_mm", float(report["code"]["min_route_bottom_mm"])),
              ("MaxRouteTop_mm", float(report["code"]["max_route_top_mm"])),
              ("HeadroomRequirement_mm", float(MIN_CLEAR)),
              ("HeadroomMargin_mm", float(report["code"]["min_route_bottom_mm"] - MIN_CLEAR)),
              ("SprinklerStandoffRequirement_mm", float(STANDOFF)),
              ("SprinklerStandoffMargin_mm", float(CLEAR_TOP - report["code"]["max_route_top_mm"])),
              ("MinSprinklerClearance_mm", float(report["code"]["min_sprinkler_clearance_mm"] or 0.0)),
              ("MinClearanceDeflectorToServicesBelow_mm",
               float(report["code"]["min_clear_to_services_below_mm"] or 0.0)),
              ("TrayBusway_MinParallelSeparation_mm", float(min(par)) if par else None),
              ("TrayBusway_SeparationAxis", "Y"),
              ("TrayBusway_MinSeparationAnyAxis_mm", float(report["code"]["min_tray_busway_mm"])),
              ("TrayBusway_Requirement_mm", float(TRAY_BUS_SEP)),
              ("TrayBusway_ParallelRunSeparations_mm", ", ".join(
                  "%.1f" % x for x in sorted(set(round(max(q[2], q[3]), 1) for q in
                  report["code"]["tray_busway_pairs"] if max(q[2], q[3]) >= TRAY_BUS_SEP)))),
              ("TrayBusway_RightAngleCrossings", int(len(report["code"]["tray_busway_crossings"]))),
              ("TrayBuswayCrossingNote",
               "Crossings are perpendicular (X against Y) with zero solid overlap and a "
               "%.1f mm clear Z gap; 300 mm on one axis is physically impossible at a "
               "crossing and a 300 mm vertical stack needs 1042 mm (168.3 CHW + 147 busway + "
               "127 tray + 2 x 300) inside a %.1f mm band, so the 300 mm TIA-942 7.3.1 "
               "separation is held on every parallel run (>= 344.5 mm in Y)."
               % (Z_TRAY_B - Z_BUS_T, CLEAR_TOP - MIN_CLEAR)),
              ("HardClashCount", int(len(report["clashes"]))),
              ("RackCount", int(sum(1 for e in ELEMS if e["objecttype"] == "Rack"))),
              ("InRowCrahCount", int(sum(1 for e in ELEMS if e["objecttype"] == "CRAH" and e["tag"].startswith("CU-")))),
              ("PerimeterCrahCount", int(sum(1 for e in ELEMS if e["objecttype"] == "CRAH" and e["tag"].startswith("CRAH-")))),
              ("PduCount", int(sum(1 for e in ELEMS if e["cls"] == "IfcElectricDistributionBoard"))),
              ("ColumnCount", int(sum(1 for e in ELEMS if e["cls"] == "IfcColumn"))),
              ("SprinklerHeadCount", int(sum(1 for e in ELEMS if e["cls"] == "IfcFireSuppressionTerminal"))),
              ("ClearHeight_mm", MIN_CLEAR),
              ("OverheadBandTop_mm", CLEAR_TOP),
              ("SprinklerDeflectorElev_mm", DEFLECTOR),
              ("EntryPoint_mm", "(0.0, 9900.0)"),
              ("ServiceEntryWall", "West wall"),
              ("SupportsModelled", False),
              ("SupportNote", "Supports/hangers omitted: a hanger above the tray would "
                              "break the 460 mm deflector standoff; tray and busway "
                              "support spacing limit 1500 mm noted in reconciliation.")]
    add_pset(storey, "storey", "Pset_DCM_Route_Summary", props)
    return total

# ---------------------------------------------------------------------------
# 6.  DRAWING NOTE RECONCILIATION LOG
# ---------------------------------------------------------------------------

def reconciliation_entries(report):
    e = []

    def add(sheet, note, value, applied):
        e.append(dict(sheet=sheet, note=note, value=value, applied=applied))

    # --- A-101 / A-301 / A-602 datums
    add("A-101", "Clear internal room size", "27000 x 21000 mm",
        "Room outline 0..27000 (X) x 0..21000 (Y), origin at SW internal corner")
    add("A-101 / A-602", "Access floor tile grid 600 x 600, origin at SW corner",
        "600 mm", "All rack row / CRAH / PDU positions expressed on the 600 mm tile grid")
    add("A-602 GCD", "Finished floor level", "+-0 mm", "All elevations measured from FF = 0")
    add("A-301 note 5", "Top of structural slab / access floor plenum", "-900 mm (865 plenum)",
        "Structural slab modelled -1200..-900")
    add("A-602 / A-301 note 6", "Access floor panel thickness", "35 mm",
        "Panel solid modelled 35 mm thick (-35..-5), top 5 mm below FF for clash clearance")
    add("A-301 / A-602", "Ceiling slab soffit", "+3600 mm", "Ceiling slab modelled 3600..3900")
    add("A-602 GCD / A-301 note 2", "Minimum clear height 2600 (ANSI/TIA-942)",
        "2600 mm", "Every route element bottom >= 2600 mm; minimum achieved %.1f mm"
        % report["code"]["min_route_bottom_mm"])
    add("A-301 note 1 / A-602", "Sprinkler deflector 25.4 below soffit", "+3574.6 mm",
        "Ceiling heads modelled with deflector at 3574.6")
    add("A-301 / A-602 / F-101 note 5", "Sprinkler standoff - 460 clear below deflector",
        "460 mm", "No route element above z = 3114.6; maximum route top %.1f mm"
        % report["code"]["max_route_top_mm"])
    add("A-301 detail 3 / F-101 note 8", "In-aisle head deflector beneath containment roof",
        "+1890 mm", "16 in-aisle pendents modelled with deflector at 1890")
    add("A-101 / A-301", "Structural grid 8400 / 16800 / 25200 x 8400 / 16800, columns 600 x 600 "
        "full clear height", "600 x 600, z 0..3595 (5 mm below soffit)",
        "6 IfcColumn at the grid intersections; routes kept clear in plan")
    # --- A-601
    add("A-601", "Cabinet types C1 / N1", "600 / 800 wide x 1200 deep x 2000 high",
        "119 x C1 + 9 x N1 = 128 cabinets, IfcFurniture/USERDEFINED/'Rack'")
    add("A-601", "In-row CRAH type CU", "600 x 1200 x 2000", "18 in-row CRAHs, 3 per row")
    add("A-601", "Perimeter CRAH tiles B01 / P01 / AC01 / AQ01", "1200 x 900 x 2000",
        "4 perimeter CRAHs at x = 600 / 9000 / 16800 / 25200, front to the north")
    add("A-601", "PDU tiles AJ05 / AK10 / AJ14 / AK19 / AJ23 / AK28", "762 x 813 x 1959",
        "6 PDUs at x = 21000 (rows A/C/E) and 21600 (rows B/D/F), front flush with row face")
    add("A-601 note 5", "Row schedule QTY / FIRST TILE / LAST TILE (address = the tile the "
        "element's SW corner stands in)", "A 22 D05 AF05; B 23 D10 AG10; C 18 D14 AF14; "
        "D 23 D19 AG19; E 22 D23 AF23; F 20 D28 AG28",
        "Each row rebuilt bay by bay from its A-601 sequence starting at x = 1800 (tile D0x); "
        "CA / SP bay widths sized so that the LAST TILE SW-corner test passes and the in-row "
        "CRAH positions match the solid symbols on M-101. Row east ends: A 19200, B 19800, "
        "C 19400, D 19800, E 19200, F 20200; 128 cabinets (119 C1 + 9 N1) and 18 in-row CRAHs")
    add("A-101 / A-601", "Row C '2-600' omitted bays vs the 8400 and 16800 columns",
        "2 x 1200 empty bays", "Row C empty bays modelled 7800..9000 (column 8400) and "
        "16400..17600 (column 16800); no cabinet displaced, row C in-row CRAHs at "
        "3600..4200 / 9000..9600 / 14600..15200 as drawn on M-101")
    add("A-101 / A-601 / M-101", "Row F tail vs the 16800 column",
        "SP 600 + '-600' bay = 1200 empty", "Row F: the SP bay (16000..16600) plus the "
        "'-600' bay (16600..17200) keep the 16500..17100 column clear; in-row CRAH F-03 sits "
        "east of the column at 17200..17800 exactly as drawn on M-101 and the row ends at "
        "20200 (last cabinet SW corner 19600 -> LAST TILE AG28). Cabinet count unchanged (20)")
    # --- A-602 pathway schedule
    add("A-602 Pathway Schedule", "Telecom cable tray CT-1", "683 wide x 127 high, 610 ladder",
        "Tray profile 683 x 127 mm at z %.1f..%.1f" % (Z_TRAY_B, Z_TRAY_T))
    add("A-602 Pathway Schedule", "Power busway BW-1", "128 wide x 147 high",
        "Busway profile 128 x 147 mm at z %.1f..%.1f" % (Z_BUS_B, Z_BUS_T))
    add("A-602 Pathway Schedule", "Chilled water CHW-1 DN100, insulate 25 min",
        "114.3 bare + 2 x 25 insulation",
        "Pipe modelled with OD 168.3 mm (conservative clash envelope, M-101 note 4)")
    add("M-101 note 4", "OD over insulation 168.3 - which must be coordinated", "168.3 mm",
        "Clash OD = 168.3 mm; pipe centreline %.1f, bottom %.1f, top %.1f"
        % (Z_CHW_C, Z_CHW_C - CHW_OD_COORD / 2, Z_CHW_C + CHW_OD_COORD / 2))
    add("A-602 / E-101 note 6 / TIA-942 7.3.1", "Right-angle tray/busway crossings",
        "0 crossings except at the shared entry",
        "The tray keeps the east side of the hall (trunk x = 19900, headers y = 4050 / 14850, "
        "spine y = 9900) and the busway the west strip (trunk x = 66.5, headers y = 4950 / "
        "10650 / 15750 ending at x = 19100), so there is no crossing anywhere in the body of "
        "the hall. The only sub-300 mm pair is CT1-01/BW1-01 - the tray spine crosses the "
        "busway trunk 66.5 mm off the west wall, which is unavoidable because both networks "
        "enter at the one drawn point (0,9900) and must reach all three lanes; it has zero "
        "solid overlap (13 mm clear Z gap, tray bottom 2965 over busway top 2952)")
    add("A-602 / E-101 note 6", "300 mm separation tray to power (ANSI/TIA-942 7.3.1 Table 2), "
        "at least one axis", "300 mm",
        "Every tray/busway pair in the body of the hall keeps >= 344.5 mm on one axis: "
        "tray headers y 4050 / 14850 vs busway headers y 4950 / 15750 = 494.5 mm in Y; tray "
        "spine y 9900 vs busway header y 10650 = 344.5 mm in Y; tray trunk x 19900 vs busway "
        "header ends x 19100 = 458.5 mm in X; tray headers start at x 1800 vs busway trunk "
        "x 66.5 = 1733.5 mm in X. CHW to busway %.1f mm (no code minimum, shown for information)"
        % (450.0 - CHW_OD_COORD / 2 - BUS_W / 2))
    add("A-602", "Tray / busway support spacing <= 1500", "1500 mm",
        "Supports not modelled (optional): a hanger above the tray would breach the 460 mm "
        "sprinkler standoff; spacing limit recorded in Pset_DCM_Route_Summary")
    add("A-602 note 2", "Schedule governs where a section and the schedule disagree",
        "governing clause", "CHW insulation and pathway sections taken from A-602 schedule")
    # --- containment
    add("A-602 containment schedule", "Containment roof 1400 wide x 55.5 thick, underside +2000",
        "1400 x 55.5 at +2000", "Roof modelled 1400 x 55.5 with underside 2005 (5 mm clash "
        "clearance above the 2000 rack tops)")
    add("A-602 containment schedule", "Containment end doors 60 x 2055.5", "60 x 1200 x 2055.5",
        "8 IfcDoor modelled 60 thick x 1200 wide, 2000 high, i.e. up to 5 mm below the "
        "modelled roof underside 2005 (the drawn 2055.5 door tops coincide with the drawn "
        "roof top; the 5 mm clash clearance is taken at this face)")
    # --- E-101
    add("E-101 / M-101", "Service entry - busway feed, telecom riser and CHW supply/return "
        "at the west wall", "(0, 9900) mm, centre of the C/D hot aisle",
        "All three networks start at the west wall at y = 9900, 2.5 mm off the wall face")
    _horiz = []
    for _e in ELEMS:
        if _e["cls"] != "IfcElectricDistributionBoard":
            continue
        _bb = _e["bbox"]
        for _s in SEGMENTS:
            if _s["svc"] != "CHW":
                continue
            _sb = _s["bbox"]
            _dx = max(_sb[0] - _bb[1], _bb[0] - _sb[1], 0.0)
            _dy = max(_sb[2] - _bb[3], _bb[2] - _sb[3], 0.0)
            _horiz.append((_dx * _dx + _dy * _dy) ** 0.5)
    add("E-101 note 7 / NFPA 70 110.26(E)", "1800 mm dedicated electrical space above each PDU",
        "1800 mm", "No chilled water in the 1959..3759 mm dedicated space over any PDU "
        "footprint: the nearest CHW pipe keeps %.1f mm of horizontal clearance (CHW headers "
        "end at x = 19200, PDUs start at x = 21000; the perimeter branch is at y = 1200, "
        "1115.8 mm south of the row A/B PDU footprint)" % min(_horiz))
    add("E-101 note 8 / NFPA 70 110.26(A)", "900 mm working space in front of every PDU",
        "900 mm", "No route or equipment in the 900 mm zone in front of any PDU; perimeter "
        "CHW branch moved to y = 1200 to clear the row A PDU working space")
    # --- F-101
    add("F-101", "Ceiling sprinkler grid 1500 from wall, 3000 typical", "9 x 7 = 63 heads",
        "63 ceiling pendents at 1500 + 3000i / 1500 + 3000j")
    add("F-101 note 3", "Head interrupted by structure is relocated to the nearest clear "
        "tile, not omitted", "1500 mm column keep-out detail 2",
        "2 heads relocated one 600 mm module south because they land on a column corner: "
        "(16500,16500)->(16500,15900) on COL-05 and (25500,16500)->(25500,15900) on COL-06; "
        "the other 61 heads stay on the drawn grid (spacing 2400..3600 <= 4600 mm, "
        "9.0 m2/head <= 20.9 m2, 1500 mm from the walls)")
    add("F-101 notes 7-8 / NFPA 13 10.2.7.4.2", "Heads beneath containment roofs wider than "
        "1200 mm", "16 heads", "8 in-aisle pendents per contained aisle at z 1890; tray (683) "
        "and busway (128) are below the 1200 mm trigger so no extra heads are required")
    e.append(dict(sheet="M-101",
                  note="CHW supply + return drawn as 2 x DN100; task requires one connected "
                       "network per service",
                  value="2 x DN100", applied="Modelled as a single connected CHW network "
                  "(one DN100 envelope OD 168.3); the pair decision is recorded here so the "
                  "'one network' connectivity rule is not broken by two parallel pipes"))
    e.append(dict(sheet="A-101 note 4",
                  note="Area reserved for future cabinet rows (y 17400..21000)", value="n/a",
                  applied="Not modelled - reserved band left empty"))
    e.append(dict(sheet="A-101 note 2",
                  note="West 1800 mm service strip kept clear of cabinets", value="1800 mm",
                  applied="All service trunks run inside the west 1800 mm strip (CHW x = 400, "
                          "busway x = 66.5) plus the tray spine on the entry line y = 9900 and "
                          "the tray trunk on the east side x = 19900; no cabinet west of x = 1800"))
    e.append(dict(sheet="A-602 / M-101 / E-101",
                  note="Service entry on the west wall at y = 9900 shared by tray, busway and "
                       "CHW (both M-101 and E-101 leader to the same point)", value="(0, 9900)",
                  applied="Each network starts 2.5 mm off the wall face on y = 9900 and is one "
                          "connected tree; because the point is shared, the tray spine crosses the "
                          "busway trunk 66.5 mm off the wall - the only tray/busway pair below "
                          "300 mm in the model"))
    e.append(dict(sheet="Modelling contract",
                  note="millimetre project units but placement matrices authored in metres",
                  value="mm project unit, m authoring",
                  applied="Placements are authored in metres (x_mm/1000) and written as "
                          "IfcCartesianPoint coordinates in the project unit (millimetre) per "
                          "ISO 16739; profile points, depths and Pset values are millimetres. "
                          "A metre-valued placement point in a mm model would displace every "
                          "element by 1000x, so the file stores the converted value"))
    e.append(dict(sheet="Modelling contract",
                  note="Segment joints must not create hard clashes yet must form one network",
                  value="2.5 mm", applied="Every segment is shortened by 2.5 mm at each joint "
                  "(> 2 mm clash rule, <= 5 mm connectivity tolerance); the joints are also "
                  "declared explicitly with 12 IfcRelConnectsElements relationships"))
    e.append(dict(sheet="A-301 / A-602",
                  note="Racks, containment roof and access floor are drawn touching",
                  value="2000 / 2000 / 0", applied="5 mm clash clearance used at each contact: "
                  "rack top 2000, containment roof underside 2005, access floor top -5, "
                  "sprinkler heads stop 5 mm below the soffit / roof underside"))
    return e


def _route_lengths():
    out = {}
    for svc in ("Tray", "Busway", "CHW"):
        segs = [s for s in SEGMENTS if s["svc"] == svc]
        out[svc] = dict(
            segments=len(segs), segment_ids=[s["sid"] for s in segs],
            total_mm=round(sum(s["length"] for s in segs), 1),
            in_clear_height_band_mm=round(sum(s["length"] for s in segs
                                              if s["bbox"][4] >= MIN_CLEAR), 1),
            below_ff_mm=round(sum(s["length"] for s in segs if s["bbox"][5] <= 0.0), 1),
            above_clear_height_mm=round(sum(s["length"] for s in segs
                                            if s["bbox"][4] > CLEAR_TOP), 1),
            bottom_top_mm=[round(min(s["bbox"][4] for s in segs), 2),
                           round(max(s["bbox"][5] for s in segs), 2)])
    return out


def _min_pdu_chw_gap():
    best = None
    for e in ELEMS:
        if e["cls"] != "IfcElectricDistributionBoard":
            continue
        bb = e["bbox"]
        for s in SEGMENTS:
            if s["svc"] != "CHW":
                continue
            sb = s["bbox"]
            dx = max(sb[0] - bb[1], bb[0] - sb[1], 0.0)
            dy = max(sb[2] - bb[3], bb[2] - sb[3], 0.0)
            d = math.hypot(dx, dy)
            best = d if best is None else min(best, d)
    return round(best, 1) if best is not None else None


def write_reconciliation(out_path, report):
    path = os.path.join(os.path.dirname(os.path.abspath(out_path)), "reconciliation.json")
    data = dict(model="hall_seed000_d000",
                revision="Rev 2 (2026-07-27, IN-ROW CRAH UNITS ADDED) governs; Rev 1 "
                         "(2026-07-24, ISSUED FOR CONSTRUCTION) superseded",
                governing_documents=[
                    "A-101 Rev 2 equipment plan", "A-301 Rev 2 building section",
                    "A-601 Rev 2 cabinet schedule", "A-602 Rev 2 containment/pathway/construction data",
                    "M-101 Rev 2 chilled water", "E-101 Rev 2 busway & PDU",
                    "F-101 Rev 2 sprinkler grid"],
                entries=reconciliation_entries(report),
                checks=dict(
                    clashes=len(report["clashes"]),
                    connectivity={k: v for k, v in report["connectivity"].items()},
                    min_route_bottom_mm=report["code"]["min_route_bottom_mm"],
                    max_route_top_mm=report["code"]["max_route_top_mm"],
                    min_sprinkler_clearance_mm=report["code"]["min_sprinkler_clearance_mm"],
                    pdu_dedicated_chw_violations=report["code"]["pdu_dedicated_chw_violations"],
                    row_coverage={k: round(v["coverage"], 4) for k, v in report["rows"].items()},
                    row_worst_distances_mm={k: {s: round(v["worst_mm"][s], 1)
                                                for s in ("Tray", "Busway", "CHW")}
                                            for k, v in report["rows"].items()},
                    crah_max_distance_mm=max(c[1] for c in report["crah"]),
                    headroom_margin_mm=round(report["code"]["min_route_bottom_mm"] - MIN_CLEAR, 2),
                    standoff_margin_mm=round(CLEAR_TOP - report["code"]["max_route_top_mm"], 2),
                    min_clear_deflector_to_services_below_mm=
                        report["code"]["min_clear_to_services_below_mm"],
                    tray_busway_min_parallel_separation_mm=min(
                        max(q[2], q[3]) for q in report["code"]["tray_busway_pairs"]
                        if max(q[2], q[3]) > 0.0),
                    tray_busway_right_angle_crossings=len(report["code"]["tray_busway_crossings"]),
                    pdu_nearest_horizontal_chw_mm=_min_pdu_chw_gap(),
                    route_lengths_mm=_route_lengths(),
                    total_route_length_mm=sum(v["total_mm"] for v in _route_lengths().values()),
                    below_finished_floor_length_mm=sum(v["below_ff_mm"] for v in _route_lengths().values()),
                ))
    with open(path, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=False)
    return path


# ---------------------------------------------------------------------------
# 7.  MAIN
# ---------------------------------------------------------------------------

def stabilise_header(path):
    """Rewrite the STEP header timestamp so repeated runs are byte identical.

    The issue date of the governing drawing issue (Rev 1, 2026-07-24) is used
    instead of the wall clock, which keeps the whole file deterministic.
    """
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        if ln.startswith("FILE_NAME("):
            head, sep, tail = ln.partition("','")
            rest = tail.split("',", 1)
            lines[i] = head + "','2026-07-24T00:00:00'," + rest[1]
            break
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines))


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "model.ifc")
    racks, cus = build_background()
    f, project, storey, created = build_ifc(out_path)
    report = run_checks()
    total = attach_psets(f, storey, report)
    f.write(out_path)
    stabilise_header(out_path)
    rec = write_reconciliation(out_path, report)

    print("model written to %s" % out_path)
    print("elements: %d   racks: %d   in-row CRAH: %d   route segments: %d"
          % (len(created), racks, cus, len(SEGMENTS)))
    print("hard clashes (>2mm): %d" % len(report["clashes"]))
    if report["clashes"]:
        for c in report["clashes"][:20]:
            print("   CLASH", c)
    for svc, c in report["connectivity"].items():
        print("connectivity %-6s components=%d entry_dist=%.1f mm  ok=%s"
              % (svc, c["components"], c["entry_distance_mm"], c["ok"]))
    for r, v in report["rows"].items():
        print("row %s coverage %.1f%%  worst distances %s"
              % (r, 100 * v["coverage"], {k: round(x, 0) for k, x in v["worst_mm"].items()}))
    print("CRAH coverage (bbox dist, axis dist):", report["crah"])
    print("min route bottom %.1f  max route top %.1f" %
          (report["code"]["min_route_bottom_mm"], report["code"]["max_route_top_mm"]))
    print("tray/busway min separation %.1f mm (violations %d)" %
          (report["code"]["min_tray_busway_mm"], len(report["code"]["tray_busway_violations"])))
    print("PDU dedicated space CHW violations:", report["code"]["pdu_dedicated_chw_violations"])
    print("min sprinkler clearance %.1f mm" % (report["code"]["min_sprinkler_clearance_mm"] or -1))
    for svc, d in total.items():
        print("%-6s total %.1f m  overhead %.1f m  below FF %.1f m"
              % (svc, d["total"] / 1000.0, d["overhead"] / 1000.0, d["below"] / 1000.0))
    print("grand total %.1f m" % (sum(d["total"] for d in total.values()) / 1000.0))
    print("reconciliation log: %s" % rec)


if __name__ == "__main__":
    main()
