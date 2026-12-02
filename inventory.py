"""Compact corpus inventory for the PLE harness.

`build_inventory_command` returns a bash command that lists the task files,
previews small text files, counts PDF pages and probes which tools and Python
modules exist in the container. `parse_inventory_output` turns its output into
a dict and `format_inventory` renders that dict as text for the model's first
message. `revision_groups` finds files that look like versions of one document.
"""

from __future__ import annotations

import base64
import json
import posixpath
import re
import shlex
from collections import Counter
from typing import Any

MAX_FILES = 2000
FALLBACK_MARK = "@@PLE_FALLBACK"  # first line of the no-python3 listing
_FILE_PREFIX = "@@F "  # fallback line: one relative file path
_TOOL_PREFIX = "@@T "  # fallback line: one executable found on PATH

_TOOLS = (
    "python3 pdftotext pdfinfo pdftoppm libreoffice soffice pandoc gs convert"
    " tesseract ifcconvert IfcConvert freecad freecadcmd gmsh ccx octave R java"
    " node unzip sqlite3 opensees OpenSees"
).split()
_MODULES = (
    "numpy scipy sympy pandas openpyxl xlrd docx pptx pypdf PyPDF2 fitz"
    " pdfplumber pdfminer reportlab fpdf matplotlib ezdxf ifcopenshell shapely"
    " networkx pint handcalcs sectionproperties anastruct openseespy pandapower"
    " pvlib CoolProp fluids ht thermo geopandas pyproj trimesh cadquery OCC"
).split()

# Runs inside the container (stdlib only, Python 3.8 compatible). __TOOLS__ and
# __MODULES__ are replaced by the lists above. "files" is the last key of the
# JSON so that output cut off by the transport can still be salvaged.
_SCRIPT = r'''
import os, sys, re, json, time, shutil, stat
import importlib.util
T0 = time.time()
WALK_S, TOTAL_S, MAX_FILES, MAX_SCAN, MAX_JSON = 10.0, 25.0, 2000, 200000, 90000
SKIP = (".git", "node_modules", "__pycache__", ".venv")
TEXT = ("md", "txt", "csv", "json", "yaml", "yml", "xml", "html", "eml", "tex", "py", "inp", "ini", "cfg")
TOOLS = __TOOLS__
MODULES = __MODULES__
HINT = re.compile(r"readme|brief|instruction|scope|spec|task|prompt|requirement|overview|summary|basis", re.I)
PAGE = re.compile(rb"/Type\s*/Page[^s]")
def disp(p): return os.fsencode(p).decode("utf-8", "replace")
def name(rel): return rel.rsplit("/", 1)[-1]
def ext(rel): return name(rel).rsplit(".", 1)[-1].lower() if "." in name(rel).strip(".") else ""
def walk(root):
  rows, nbytes, late = [], 0, False
  for dp, dns, fns in os.walk(root, followlinks=False):
    dns[:] = sorted(d for d in dns if d not in SKIP and not d.startswith("."))
    for fn in sorted(fns):
      p = os.path.join(dp, fn)
      try:
        st = os.stat(p)
      except OSError:
        continue
      if fn in (".DS_Store", "Thumbs.db") or not stat.S_ISREG(st.st_mode):
        continue
      rows.append((disp(os.path.relpath(p, root)).replace(os.sep, "/"), st.st_size, int(st.st_mtime)))
      nbytes += st.st_size
      if len(rows) >= MAX_SCAN or (len(rows) % 200 == 0 and time.time() - T0 > WALK_S):
        late = True
        break
    if late or time.time() - T0 > WALK_S:
      return rows, nbytes, True
  return rows, nbytes, late
def preview(p, e):
  with open(p, "rb") as f:
    raw = f.read(8192)
  if b"\0" in raw:
    return None
  s = raw.decode("utf-8", "replace")
  if e == "html":
    s = re.sub(r"(?is)<(script|style).*?</\1>|<[^>]+>", " ", s)
  elif e == "eml":
    head, _, body = s.replace("\r\n", "\n").partition("\n\n")
    keep = [l for l in re.sub(r"\n[ \t]+", " ", head).splitlines()
            if l.lower().startswith(("from:", "to:", "date:", "subject:"))]
    s = " | ".join(keep) + " | " + body
  return " ".join(s.split())[:300]
def pages(p):
  with open(p, "rb") as f:
    b = f.read(5 * 1024 * 1024)
  return (len(PAGE.findall(b)) or None) if b[:1024].find(b"%PDF") >= 0 else None
def main():
  root = sys.argv[1] if len(sys.argv) > 1 else "."
  out = {"workdir": root, "total_files": 0, "total_bytes": 0, "truncated": False, "previews": {},
         "pdf_pages": {}, "tools": dict((t, bool(shutil.which(t))) for t in TOOLS), "modules": {}, "files": []}
  for m in MODULES:
    try:
      out["modules"][m] = importlib.util.find_spec(m) is not None
    except Exception:
      out["modules"][m] = False
  rows = []
  try:
    if not os.path.isdir(root):
      out["error"] = "not a directory: " + root
    rows, nbytes, late = walk(root)
    out["total_files"], out["total_bytes"], out["truncated"] = len(rows), nbytes, late
    keep = rows
    if len(rows) > MAX_FILES:
      keep = sorted(rows, key=lambda r: (r[0].count("/"), r[0]))[:MAX_FILES]
      out["truncated"] = True
    out["files"] = [{"path": r[0], "size": r[1], "mtime": r[2]} for r in sorted(keep)]
  except Exception as e:
    out["error"] = str(e)[:200]
  cand = [r for r in rows if 0 < r[1] < 2 * 1024 * 1024 and ext(r[0]) in TEXT]
  cand.sort(key=lambda r: (0 if HINT.search(name(r[0])) else 1, r[0].count("/"), r[0]))
  for r in cand:
    if len(out["previews"]) >= 40 or time.time() - T0 > TOTAL_S:
      break
    try:
      t = preview(os.path.join(root, r[0]), ext(r[0]))
    except Exception:
      t = None
    if t:
      out["previews"][r[0]] = t
  pdfs = sorted((r for r in rows if ext(r[0]) == "pdf"), key=lambda r: (r[0].count("/"), r[0]))
  for r in pdfs[:80]:
    if time.time() - T0 > TOTAL_S:
      break
    try:
      out["pdf_pages"][r[0]] = pages(os.path.join(root, r[0]))
    except Exception:
      out["pdf_pages"][r[0]] = None
  s = json.dumps(out, separators=(",", ":"))
  while len(s) > MAX_JSON and (out["files"] or out["previews"]):
    if out["files"]:
      out["files"] = out["files"][: len(out["files"]) * 4 // 5]
      out["truncated"] = True
    else:
      out["previews"].popitem()
    s = json.dumps(out, separators=(",", ":"))
  sys.stdout.write(s + "\n")
try:
  main()
except Exception as exc:
  sys.stdout.write(json.dumps({"error": str(exc)[:200], "files": [], "total_files": 0}) + "\n")
'''

INVENTORY_SCRIPT: str = _SCRIPT.replace("__TOOLS__", repr(_TOOLS)).replace(
    "__MODULES__", repr(_MODULES)
)


def build_inventory_command(workdir: str) -> str:
  """Builds the bash command that prints the inventory of `workdir`.

  With python3 it runs `INVENTORY_SCRIPT` (base64-embedded) and prints one JSON
  line. If python3 is missing or prints nothing usable, it falls back to
  `find` and prints `@@PLE_FALLBACK`, then `@@F <relative path>` and
  `@@T <tool>` lines.

  Args:
    workdir: Directory in the task container to inventory.

  Returns:
    A shell command string for `bash -c`.
  """
  b64 = base64.b64encode(INVENTORY_SCRIPT.encode("utf-8")).decode("ascii")
  wd = shlex.quote(workdir)
  find = (
      f"cd {wd} 2>/dev/null && find . -maxdepth 6 -type f ! -path '*/.*'"
      " ! -path '*/node_modules/*' ! -path '*/__pycache__/*' 2>/dev/null"
      f" | head -n {MAX_FILES} | sed 's|^\\./|{_FILE_PREFIX}|'"
  )
  return "\n".join([
      'out=""',
      "if command -v python3 >/dev/null 2>&1; then",
      f"  out=$(python3 -c 'import base64;exec(base64.b64decode(\"{b64}\"))' {wd} 2>/dev/null)",
      "fi",
      'case "$out" in',
      '  "{"*) printf \'%s\\n\' "$out" ;;',
      "  *)",
      f"    echo '{FALLBACK_MARK}'",
      f"    ({find})",
      f"    for t in {' '.join(_TOOLS)}; do",
      f'      command -v "$t" >/dev/null 2>&1 && echo "{_TOOL_PREFIX}$t"',
      "    done",
      "    true ;;",
      "esac",
  ])


def _parse_fallback(lines: list[str]) -> dict[str, Any]:
  """Builds the minimal inventory dict from fallback listing lines."""
  paths = [ln[len(_FILE_PREFIX):].strip() for ln in lines if ln.startswith(_FILE_PREFIX)]
  files = [{"path": p, "size": None, "mtime": None} for p in paths if p]
  tools = {ln[len(_TOOL_PREFIX):].strip(): True for ln in lines if ln.startswith(_TOOL_PREFIX)}
  return {
      "fallback": True, "files": files, "total_files": len(files),
      "total_bytes": None, "truncated": len(files) >= MAX_FILES,
      "previews": {}, "pdf_pages": {}, "tools": tools, "modules": {},
  }


def parse_inventory_output(output: str) -> dict[str, Any]:
  """Parses the output of `build_inventory_command`.

  Args:
    output: Raw command output.

  Returns:
    The inventory dict (keys `files`, `total_files`, `total_bytes`,
    `truncated`, `previews`, `pdf_pages`, `tools`, `modules`). For the fallback
    listing the dict has `fallback: True`, sizes of `None` and no previews or
    modules. If the JSON line was cut off in the file list, the complete
    entries are kept and `truncated` is set. Returns `{}` if nothing
    parseable is found.
  """
  lines = (output or "").splitlines()
  if any(ln.startswith(FALLBACK_MARK) for ln in lines):
    return _parse_fallback(lines)
  for line in reversed(lines):
    line = line.strip()
    if not line.startswith("{"):
      continue
    try:
      data = json.loads(line)
    except ValueError:
      cut = line.rfind(',{"path"')  # cut-off output: drop the partial entry
      if '"files":[' not in line or cut < 0:
        continue
      try:
        data = json.loads(line[:cut] + "]}")
      except ValueError:
        continue
      data["truncated"] = True
    if isinstance(data, dict):
      return data
  return {}


_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[-./ ]?(0[1-9]|1[0-2])[-./ ]?(0[1-9]|[12]\d|3[01])(?!\d)")
_REV = re.compile(r"\brev(?:ision)?[ .-]*([a-z]|\d+(?:\.\d+)*)\b")
_VER = re.compile(r"\b(?:v|ver|version)[ .-]*(\d+(?:\.\d+)*)\b")
# (pattern, status rank, superseded flag, only at the end of the name)
_STATUS = [
    (r"superseded|obsolete|outdated|void", 0, 1, False),
    (r"draft|preliminary|prelim", -2, 0, False),
    (r"issued for review|for review|ifr", -1, 0, False),
    (r"final", 2, 0, False),
    (r"issued for construction|for construction|issued for use|ifc|ifu", 3, 0, False),
    (r"as[ -]?built", 4, 0, False),
    (r"old|previous|prev|backup|bak|archived", 0, 1, True),
    (r"new|latest|current|updated|revised", 1, 0, True),
]
_STATUS = [(re.compile(r"\b(?:%s)\b%s" % (p, r"\s*$" if end else "")), rank, sup, end)
           for p, rank, sup, end in _STATUS]
_COPY = re.compile(r"(?:\s*\((\d{1,2})\)|\s+copy(?:\s*\(?(\d+)\)?)?)\s*$")
_RNUM = re.compile(r"(?<![a-z0-9])r(\d{1,2})\s*$")
_DIRSUP = re.compile(r"\b(?:superseded|obsolete|outdated|old|archived?|previous|void|backup)\b")


def _rev_info(path: str) -> tuple[str, tuple]:
  """Returns (normalized stem, sort key) of a path; later versions sort higher."""
  d, _, base = path.replace("\\", "/").rpartition("/")
  s = posixpath.splitext(base)[0].lower().replace("_", " ")
  st = {"date": 0, "rev": (-1,), "status": 0, "sup": 0, "copy": 0}

  def strip(rx, fn):
    nonlocal s
    s = rx.sub(lambda m: fn(m) or " ", s)

  def setrev(t):
    st["rev"] = max(st["rev"], t)

  def statuses(at_end):
    for rx, rank, sup, end in _STATUS:
      if end == at_end:
        strip(rx, lambda m, rank=rank, sup=sup: st.update(
            status=max(st["status"], rank, key=abs), sup=st["sup"] or sup))

  strip(_DATE, lambda m: st.update(date=int("".join(m.groups()))))
  strip(_REV, lambda m: setrev((ord(m.group(1)) - 96,) if m.group(1).isalpha()
                               else tuple(int(x) for x in m.group(1).split("."))))
  strip(_VER, lambda m: setrev(tuple(int(x) for x in m.group(1).split("."))))
  statuses(False)
  while True:
    before = s
    strip(_COPY, lambda m: st.update(copy=int(m.group(1) or m.group(2) or 1)))
    strip(_RNUM, lambda m: setrev((int(m.group(1)),)))
    statuses(True)
    if s == before:
      break
  dsup = 0 if _DIRSUP.search(d.lower().replace("_", " ")) else 1  # weaker than a revision
  key = (0 if st["sup"] else 1, st["rev"], st["date"], dsup, st["status"], st["copy"])
  return re.sub(r"[\W_]+", " ", s).strip(), key


def revision_groups(paths: list[str]) -> list[list[str]]:
  """Groups files that look like versions of the same document.

  Directories and extensions are ignored. Revision markers (`_rev3`, `-Rev B`,
  ` R2`, `_v2`, `(1)`, `_final`, `_draft`, `_superseded`, `_old`, `IFC`,
  dates) are stripped to get a stem. A group needs at least two members whose
  markers differ; files that differ only in directory or extension are not
  grouped.

  Args:
    paths: File paths (relative or absolute, `/` or `\\` separators).

  Returns:
    Groups of at least two paths, each ordered with the apparently latest
    last (higher revision, later date, final or IFC after draft, superseded
    or old first). Groups are ordered by stem.
  """
  by_stem: dict[str, list[tuple[tuple, str]]] = {}
  for p in dict.fromkeys(paths):
    stem, key = _rev_info(p)
    if stem:
      by_stem.setdefault(stem, []).append((key, p))
  return [[p for _, p in sorted(m)] for _, m in sorted(by_stem.items())
          if len(m) >= 2 and len({k for k, _ in m}) >= 2]


def _size(n: int | None) -> str:
  """Formats a byte count as B, KB or MB."""
  if n is None:
    return ""
  if n < 1024:
    return f"{n} B"
  return f"{max(1, round(n / 1024))} KB" if n < 1 << 20 else f"{n / (1 << 20):.1f} MB"


def _plural(n: int, word: str) -> str:
  return f"{n} {word}" + ("" if n == 1 else "s")


def _fit(parts: list[str], budget: int, what: str) -> str:
  """Joins `parts` while they fit in `budget`, then says how many were omitted."""
  out, used = [], 0
  for i, p in enumerate(parts):
    if used + len(p) + 1 > budget - 60:
      out.append(f"... {len(parts) - i} more {what} omitted")
      break
    out.append(p)
    used += len(p) + 1
  return "\n".join(out)


def _file_blocks(files: list[dict], pages: dict) -> list[tuple[str, str]]:
  """Per directory: (full listing, one-line summary by extension)."""
  dirs: dict[str, list] = {}
  for f in files:
    d, _, n = f["path"].rpartition("/")
    dirs.setdefault(d, []).append((n, f))
  blocks = []
  for d in sorted(dirs, key=lambda x: (x != "", x.lower())):
    items = sorted(dirs[d], key=lambda t: t[0].lower())
    label = (d + "/" if d else "./") + f" ({_plural(len(items), 'file')})"
    lines = [label]
    for n, f in items:
      bits = [_size(f["size"])] if f.get("size") is not None else []
      if pages.get(f["path"]):
        bits.append(_plural(pages[f["path"]], "page"))
      lines.append("  " + n + (f" ({', '.join(bits)})" if bits else ""))
    exts = Counter(posixpath.splitext(n)[1].lower() or "(none)" for n, _ in items)
    sizes = [f["size"] for _, f in items if f.get("size") is not None]
    short = (f"{label}: " + ", ".join(f"{e} x{c}" for e, c in exts.most_common(6))
             + (f"; {_size(sum(sizes))}" if sizes else ""))
    blocks.append(("\n".join(lines), short))
  return blocks


def _render_files(blocks: list[tuple[str, str]], budget: int) -> str:
  """Lists directories in full, collapsing the biggest first to fit `budget`."""
  use = [b[0] for b in blocks]
  total = sum(len(u) + 1 for u in use)
  for i in sorted(range(len(blocks)), key=lambda i: -len(blocks[i][0])):
    if total <= budget:
      break
    if len(blocks[i][1]) < len(use[i]):
      total -= len(use[i]) - len(blocks[i][1])
      use[i] = blocks[i][1]
  return _fit(use, budget, "directories")


def _render_previews(prev: dict[str, str], budget: int) -> str:
  """One line per preview, shortened evenly when `budget` is tight."""
  cap = 320
  if sum(min(len(t), cap) + len(p) + 5 for p, t in prev.items()) > budget:
    cap = max(80, budget // max(len(prev), 1) - 40)
  return _fit([f"- {p}: {t[:cap]}" + ("..." if len(t) > cap else "") for p, t in prev.items()],
              budget, "previews")


def format_inventory(data: dict[str, Any], max_chars: int = 12000) -> str:
  """Renders an inventory dict as compact text for the model.

  Sections: totals, available tools, available Python modules, files grouped
  by directory (size, PDF pages), possible revision groups, text previews. If
  the text would exceed `max_chars`, previews shrink first (down to a floor of
  about 15% of the budget), then big directories collapse to counts by
  extension, then trailing directories are omitted. The result never exceeds
  `max_chars`.

  Args:
    data: Dict from `parse_inventory_output`.
    max_chars: Hard cap on the length of the returned text.

  Returns:
    The text, or "" if `data` is empty.
  """
  if not data:
    return ""
  files = [f for f in (data.get("files") or []) if isinstance(f, dict) and f.get("path")]
  pages = data.get("pdf_pages") or {}
  total = data.get("total_files", len(files))
  line = f"Inventory of {data.get('workdir') or 'the working directory'}: {_plural(total, 'file')}"
  if data.get("total_bytes") is not None:
    line += ", " + _size(data["total_bytes"])
  line += "."
  if data.get("truncated"):
    line += f" Listing truncated: {len(files)} of {total} files shown."
  if data.get("fallback"):
    line += " (python3 missing in the container: names only, no sizes, previews or module list.)"
  if data.get("error"):
    line += f" Inventory error: {data['error']}"
  tools = [t for t, ok in (data.get("tools") or {}).items() if ok]
  head = [line, "Tools in the container: " + (", ".join(tools) or "none of the usual ones found")]
  if data.get("modules"):
    mods = [m for m, ok in data["modules"].items() if ok]
    head.append("Python modules: " + (", ".join(mods) or "none of the checked ones"))
  head_text = "\n".join(head)

  groups = revision_groups([f["path"] for f in files])
  rev_text = ""
  if groups:
    rev_text = ("Possible revisions of the same document (decide which one governs before using it):\n"
                "(each group is listed oldest to newest by file name)\n"
                + _fit(["- " + " -> ".join(g) for g in groups], max(300, max_chars // 4), "groups"))

  prev = data.get("previews") or {}
  floor = min(len(_render_previews(prev, 10**9)), max(400, max_chars * 15 // 100)) if prev else 0
  fixed = len(head_text) + len(rev_text) + 120  # plus section headers and newlines
  files_text = _render_files(_file_blocks(files, pages), max_chars - fixed - floor) if files else ""
  prev_budget = max_chars - fixed - len(files_text)
  prev_text = _render_previews(prev, prev_budget) if prev and prev_budget > 120 else ""

  parts = [head_text]
  if files_text:
    parts.append("Files (size, PDF pages):\n" + files_text)
  if rev_text:
    parts.append(rev_text)
  if prev_text:
    parts.append("Text file previews (start of file):\n" + prev_text)
  out = "\n".join(parts)
  mark = "\n[...truncated]"
  return out if len(out) <= max_chars else out[:max(0, max_chars - len(mark))] + mark[:max_chars]
