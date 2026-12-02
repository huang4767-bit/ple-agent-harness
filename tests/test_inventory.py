"""Tests for inventory.py."""

import base64
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import inventory  # noqa: E402
from inventory import (  # noqa: E402
    INVENTORY_SCRIPT,
    build_inventory_command,
    format_inventory,
    parse_inventory_output,
    revision_groups,
)

FAKE_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Count 3 /Kids [3 0 R 4 0 R 5 0 R] >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R >> endobj\n"
    b"4 0 obj << /Type/Page /Parent 2 0 R >> endobj\n"
    b"5 0 obj << /Type /Page\n/Parent 2 0 R >> endobj\n"
    b"%%EOF\n"
)

FILES = {
    "README.md": "# Task brief\n\nDesign the cable tray supports for **Level 2**.\n",
    "drawings/S-201_rev2.pdf": FAKE_PDF,
    "drawings/S-201_rev3.pdf": FAKE_PDF,
    "specs/Section 26 05 19 - Cables.pdf": FAKE_PDF,
    "calcs/load_calc_v1.xlsx": b"PK\x03\x04 not really xlsx",
    "calcs/load_calc_v2.xlsx": b"PK\x03\x04 not really xlsx",
    "calcs/notes.txt": "Assumed 480 V, 3 phase.\n  Demand factor 0.8.\n",
    "emails/2025-03-14 RFI response.eml": (
        "From: eng@example.com\r\nTo: pm@example.com\r\n"
        "Received: by mx.example.com\r\n"
        "Subject: RFI 12 answer\r\nDate: Fri, 14 Mar 2025 10:00:00\r\n\r\n"
        "Use 3 inch conduit."
    ),
    ".git/config": "[core]\n",
    ".git/objects/ab/cdef": b"blob",
    "node_modules/pkg/index.js": "x",
    ".hidden/secret.txt": "secret",
}


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
  root = tmp_path_factory.mktemp("task")
  for rel, content in FILES.items():
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content if isinstance(content, bytes) else content.encode())
  return root


def run_script(workdir) -> str:
  boot = (
      "import base64;exec(base64.b64decode(\"%s\"))"
      % base64.b64encode(INVENTORY_SCRIPT.encode()).decode()
  )
  proc = subprocess.run(
      [sys.executable, "-c", boot, str(workdir)],
      capture_output=True, text=True, timeout=60,
  )
  assert proc.returncode == 0, proc.stderr
  return proc.stdout


@pytest.fixture(scope="module")
def data(tree):
  out = run_script(tree)
  assert out.count("\n") == 1  # exactly one line
  parsed = parse_inventory_output(out)
  assert parsed
  return parsed


# --- script --------------------------------------------------------------


def test_script_files_and_skips(data):
  paths = [f["path"] for f in data["files"]]
  assert "drawings/S-201_rev3.pdf" in paths
  assert "emails/2025-03-14 RFI response.eml" in paths
  assert not any(".git" in p or "node_modules" in p or ".hidden" in p for p in paths)
  assert data["total_files"] == len(paths) == 8
  assert data["truncated"] is False
  entry = next(f for f in data["files"] if f["path"] == "README.md")
  assert entry["size"] == len(FILES["README.md"]) and entry["mtime"] > 0
  assert data["total_bytes"] == sum(f["size"] for f in data["files"])


def test_script_previews(data):
  prev = data["previews"]
  assert list(prev)[0] == "README.md"  # README-like names come first
  assert prev["README.md"].startswith("# Task brief Design the cable tray")
  assert "\n" not in prev["calcs/notes.txt"] and "  " not in prev["calcs/notes.txt"]
  eml = prev["emails/2025-03-14 RFI response.eml"]
  assert "Subject: RFI 12 answer" in eml and "Use 3 inch conduit." in eml
  assert "Received:" not in eml
  assert not any(p.endswith((".pdf", ".xlsx")) for p in prev)
  assert all(len(t) <= 300 for t in prev.values())


def test_script_pdf_pages_tools_modules(data):
  assert data["pdf_pages"]["drawings/S-201_rev2.pdf"] == 3
  assert data["pdf_pages"]["specs/Section 26 05 19 - Cables.pdf"] == 3
  assert set(data["tools"]) >= {"python3", "pdftotext", "soffice", "IfcConvert", "OpenSees"}
  assert set(data["modules"]) >= {"numpy", "openpyxl", "ifcopenshell", "OCC", "sectionproperties"}
  assert all(isinstance(v, bool) for v in data["tools"].values())
  assert all(isinstance(v, bool) for v in data["modules"].values())
  assert data["modules"]["json"] if "json" in data["modules"] else True


def test_script_truncates_at_2000(tmp_path):
  for i in range(2100):
    d = tmp_path / f"d{i % 7}"
    d.mkdir(exist_ok=True)
    (d / f"f{i}.bin").write_bytes(b"x")
  data = parse_inventory_output(run_script(tmp_path))
  assert data["total_files"] == 2100
  # at most MAX_FILES entries, fewer once the JSON line reaches MAX_JSON (kept
  # under the protocol's 100 KB output cap)
  assert 1000 <= len(data["files"]) <= 2000
  assert len(json.dumps(data)) <= 100_000
  assert data["truncated"] is True


def test_script_bad_workdir_does_not_crash(tmp_path):
  data = parse_inventory_output(run_script(tmp_path / "missing"))
  assert data["total_files"] == 0 and "error" in data
  assert format_inventory(data)  # still renders


def test_script_non_pdf_named_pdf(tmp_path):
  (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
  (tmp_path / "empty.pdf").write_bytes(b"")
  data = parse_inventory_output(run_script(tmp_path))
  assert data["pdf_pages"] == {"broken.pdf": None, "empty.pdf": None}


# --- command ---------------------------------------------------------------


def test_command_embeds_script_and_quotes_workdir():
  cmd = build_inventory_command("/home/user/my task's dir")
  m = re.search(r'b64decode\("([A-Za-z0-9+/=]+)"\)', cmd)
  assert m and base64.b64decode(m.group(1)).decode() == INVENTORY_SCRIPT
  assert "python3 -c 'import base64;exec(" in cmd
  assert "'/home/user/my task'\"'\"'s dir'" in cmd
  assert "find ." in cmd and inventory.FALLBACK_MARK in cmd and "head -n 2000" in cmd
  assert "\0" not in cmd


# --- parse -----------------------------------------------------------------


def test_parse_fallback_format():
  out = "\n".join([
      inventory.FALLBACK_MARK,
      "@@F drawings/S-201_rev2.pdf",
      "@@F README.md",
      "@@F specs/Section 26 05 19 - Cables.pdf",
      "@@T python3",
      "@@T pdftotext",
      "",
  ])
  d = parse_inventory_output(out)
  assert d["fallback"] is True
  assert [f["path"] for f in d["files"]] == [
      "drawings/S-201_rev2.pdf", "README.md", "specs/Section 26 05 19 - Cables.pdf"]
  assert d["files"][0]["size"] is None
  assert d["total_files"] == 3 and d["truncated"] is False
  assert d["tools"] == {"python3": True, "pdftotext": True}
  assert d["modules"] == {} and d["previews"] == {}
  text = format_inventory(d)
  assert "names only" in text and "drawings/" in text and "pdftotext" in text
  assert "Python modules" not in text


def test_parse_json_with_noise_and_failures():
  line = json.dumps({"files": [], "total_files": 0, "tools": {}, "modules": {}})
  assert parse_inventory_output("warning: x\n" + line + "\n[exit 0]\n")["total_files"] == 0
  assert parse_inventory_output("") == {}
  assert parse_inventory_output("garbage") == {}
  assert parse_inventory_output(line[:-5]) == {}  # cut off before any file entry


def test_parse_salvages_cut_off_file_list(tree):
  line = run_script(tree).strip()
  files_at = line.index('"files":[')
  cut = line[: line.index('"mtime"', line.index("drawings/S-201_rev3.pdf", files_at))]  # mid-entry
  d = parse_inventory_output("ok\n" + cut + "\n")
  paths = [f["path"] for f in d["files"]]
  assert d["truncated"] is True and d["total_files"] == 8
  assert "drawings/S-201_rev2.pdf" in paths and "drawings/S-201_rev3.pdf" not in paths
  assert d["previews"] and d["tools"] and d["modules"]  # the keys before "files" survive
  assert format_inventory(d)


# --- revision_groups -------------------------------------------------------


def test_revision_groups_numbers_letters_and_dirs():
  paths = [
      "drawings/S-201_rev3.pdf", "drawings/S-201_rev2.pdf", "archive/S-201_rev10.pdf",
      "x/S-202 Rev B.pdf", "x/S-202 Rev A.pdf", "x/S-202 R3.pdf",
      "calcs/load_calc_v2.xlsx", "calcs/load_calc_v1.xlsx", "calcs/load_calc_v10.xlsx",
      "specs/Section 26 05 19 - Cables.pdf", "README.md",
  ]
  g = revision_groups(paths)
  assert ["drawings/S-201_rev2.pdf", "drawings/S-201_rev3.pdf", "archive/S-201_rev10.pdf"] in g
  assert ["x/S-202 Rev A.pdf", "x/S-202 Rev B.pdf", "x/S-202 R3.pdf"] in g
  assert ["calcs/load_calc_v1.xlsx", "calcs/load_calc_v2.xlsx", "calcs/load_calc_v10.xlsx"] in g
  assert len(g) == 3
  assert all(len(x) >= 2 for x in g)


def test_revision_groups_status_dates_copies():
  g = revision_groups([
      "a/Spec_final.docx", "a/Spec_draft.docx", "a/Spec.docx",
      "b/pump_IFC.pdf", "b/pump_issued_for_review.pdf", "b/pump_Superseded.pdf",
      "c/2025-03-20 RFI response.eml", "c/2025-03-14 RFI response.eml", "c/20250102_RFI response.eml",
      "d/plan (1).pdf", "d/plan.pdf", "d/plan_old.pdf", "d/plan_final_old.pdf",
      "e/cable_schedule_issued_for_construction.xlsx", "e/cable_schedule_draft.xlsx",
  ])
  assert ["a/Spec_draft.docx", "a/Spec.docx", "a/Spec_final.docx"] in g
  assert ["b/pump_Superseded.pdf", "b/pump_issued_for_review.pdf", "b/pump_IFC.pdf"] in g
  assert ["c/20250102_RFI response.eml", "c/2025-03-14 RFI response.eml",
          "c/2025-03-20 RFI response.eml"] in g
  assert ["d/plan_old.pdf", "d/plan_final_old.pdf", "d/plan.pdf", "d/plan (1).pdf"] in g
  assert ["e/cable_schedule_draft.xlsx", "e/cable_schedule_issued_for_construction.xlsx"] in g


def test_revision_groups_ignores_unrelated_and_equal_markers():
  assert revision_groups([]) == []
  assert revision_groups(["a/README.md", "b/README.md"]) == []  # no marker difference
  assert revision_groups(["d/S-201_rev2.pdf", "d/S-201_rev2.dwg"]) == []  # same rev, two formats
  assert revision_groups(["2025-03-14.eml", "2025-03-15.eml"]) == []  # date only, empty stem
  assert revision_groups(["Section 26 05 19 - Cables.pdf", "Section 26 05 20 - Panels.pdf"]) == []
  # backslash paths and duplicates
  g = revision_groups(["dwg\\A-1_rev1.pdf", "dwg\\A-1_rev2.pdf", "dwg\\A-1_rev2.pdf"])
  assert g == [["dwg\\A-1_rev1.pdf", "dwg\\A-1_rev2.pdf"]]
  # superseded folder
  g = revision_groups(["current/S-100.pdf", "superseded/S-100.pdf"])
  assert g == [["superseded/S-100.pdf", "current/S-100.pdf"]]


# --- format ----------------------------------------------------------------


def test_format_inventory_real_tree(data):
  text = format_inventory(data)
  assert text.splitlines()[0].startswith("Inventory of ") and "8 files" in text
  assert "Tools in the container:" in text
  assert "Python modules:" in text
  assert ".git" not in text and "node_modules" not in text
  assert "drawings/ (2 files)" in text and "S-201_rev2.pdf (" in text and "3 pages" in text
  assert "Possible revisions of the same document (decide which one governs before using it):" in text
  assert text.index("S-201_rev2.pdf ->") < text.index("S-201_rev3.pdf", text.index("S-201_rev2.pdf ->"))
  assert re.search(r"S-201_rev2\.pdf -> drawings/S-201_rev3\.pdf", text)
  assert "load_calc_v1.xlsx -> calcs/load_calc_v2.xlsx" in text
  assert "Text file previews" in text and "README.md: # Task brief" in text
  # unavailable tools/modules are not listed
  for name, ok in data["tools"].items():
    if not ok:
      assert name not in text.split("Python modules:")[0].split("Tools in the container:")[1]


@pytest.mark.parametrize("cap", [60, 300, 800, 1500, 3000, 12000])
def test_format_inventory_respects_max_chars_real(data, cap):
  assert len(format_inventory(data, max_chars=cap)) <= cap


def big_data(n_files=2000, n_dirs=20):
  files = [
      {"path": f"dir{i % n_dirs:02d}/sub/file_{i:04d}.{'pdf' if i % 3 else 'dxf'}",
       "size": 1000 + i * 37, "mtime": 1}
      for i in range(n_files)
  ]
  files.append({"path": "top.pdf", "size": 5_000_000, "mtime": 1})
  return {
      "files": files, "total_files": n_files + 1, "total_bytes": 123_456_789,
      "truncated": False,
      "previews": {f"dir00/sub/n{i}.txt": "lorem ipsum " * 25 for i in range(40)},
      "pdf_pages": {"top.pdf": 12},
      "tools": {"python3": True, "pdftotext": True, "gmsh": False},
      "modules": {"numpy": True, "ezdxf": True, "OCC": False},
  }


def test_format_inventory_collapses_big_directories():
  d = big_data()
  text = format_inventory(d, max_chars=6000)
  assert len(text) <= 6000
  assert "top.pdf (4.8 MB, 12 pages)" in text
  assert re.search(r"dir\d\d/sub/ \(\d+ files\): \.pdf x\d+, \.dxf x\d+; ", text)  # collapsed
  assert "Text file previews" in text  # floor keeps some previews
  assert "gmsh" not in text and "OCC" not in text
  assert "117.7 MB" in text


@pytest.mark.parametrize("cap", [200, 1000, 2500, 5000, 12000, 50000])
def test_format_inventory_respects_max_chars_big(cap):
  assert len(format_inventory(big_data(), max_chars=cap)) <= cap


def test_format_inventory_cuts_previews_before_files():
  d = big_data(n_files=30, n_dirs=3)
  full = format_inventory(d, max_chars=50000)
  assert "more previews omitted" not in full and "files:" not in full.split("Files")[1].split("Text file")[0]
  tight = format_inventory(d, max_chars=len(full) - 1500)
  assert len(tight) <= len(full) - 1500
  files_part = lambda t: t.split("Files (size, PDF pages):")[1].split("Text file previews")[0]
  assert files_part(tight).count("file_00") == files_part(full).count("file_00")  # files intact
  assert tight.count("lorem") < full.count("lorem")  # previews shortened


def test_format_inventory_truncated_and_empty():
  assert format_inventory({}) == ""
  d = big_data(n_files=50, n_dirs=2)
  d["truncated"] = True
  d["total_files"] = 9000
  text = format_inventory(d)
  assert "Listing truncated: 51 of 9000 files shown." in text
