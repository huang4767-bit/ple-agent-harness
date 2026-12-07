"""Deterministic deliverable guard: path extraction, container-side checks, reports.

Pieces:
  * extract_paths / likely_outputs: find file paths named in a task instruction.
  * CHECK_SCRIPT / build_check_command / parse_check_output: run a stdlib-only
    format sanity checker inside the task container and read its JSON back.
  * describe_problems / deliverable_summary: turn results into model-facing text.
"""

import base64
import json
import posixpath
import re

EXTENSIONS = (
  "md|txt|pdf|docx|doc|xlsx|xlsm|xls|csv|json|yaml|yml|xml|html|ifc|dxf|dwg|"
  "step|stp|stl|svg|png|jpg|jpeg|py|ipynb|zip|pptx|tex|log|dat|inp|out|kml|"
  "geojson|gpkg|shp|rvt"
)
_NAME = r"[\w@%+~-]"
_PATH_RE = re.compile(
  r"(?<![\w/\\.~@%+$}-])"
  r"((?:~/|/|\.{1,2}/)?(?:[\w@%+~.-]+/)*" + _NAME + r"[\w@%+~.-]*"
  r"\.(?:" + EXTENSIONS + r"))(?![/\\]|\.?[\w])",
  re.I,
)
_QUOTED_RE = re.compile(
  r"(?<!\w)([\"'`])((?!\s)[^\n\"'`]{1,150}?\.(?:" + EXTENSIONS + r"))\1(?!\w)",
  re.I,
)
_SPACED_PATH_RE = re.compile(
  r"^(?:~/|/|\.{1,2}/)?[\w@%+~ ()&,.-]+(?:/[\w@%+~ ()&,.-]+)*$")
_URL_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>\"'`)\]]+|\bwww\.[^\s<>\"'`)\]]+")
_DOMAIN_RE = re.compile(r"^[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|gov|edu|int|info|dev|co|uk|de|cn|ai)$", re.I)

_OUT_WORDS = (
  r"sav(?:e|es|ed|ing)|writ(?:e|es|ing|ten)|wrote|produc(?:e|es|ed|ing)|"
  r"creat(?:e|es|ed|ing)|deliver(?:s|ed|ing|able|ables|y)?|outputs?|"
  r"submit(?:s|ted|ting)?|submission|generat(?:e|es|ed|ing)|export(?:s|ed|ing)?|"
  r"prepar(?:e|es|ed|ing)|updat(?:e|es|ed|ing)|revis(?:e|es|ed|ing)|"
  r"provid(?:e|es|ing)|return(?:s|ed|ing)?|record(?:s|ed|ing)?|"
  r"plac(?:e|es|ed|ing)|stor(?:e|es|ed|ing)|issu(?:e|es|ed|ing)"
)
_IN_WORDS = (
  r"read(?:s|ing)?|see|refer(?:s|ence|ences|enced)?|attach(?:ed|ment|ments)?|"
  r"provided|supplied|inputs?|given|use|uses|used|using|load(?:s|ed|ing)?"
)
_KW_RE = re.compile(
  r"\b(?:(?P<out>" + _OUT_WORDS + r")|(?P<in>" + _IN_WORDS + r"))\b", re.I)
_SENT_RE = re.compile(r"[.!?]\s+(?=[A-Z0-9`*\"'(\[#-])|\n\s*\n|;\s")


def _blank(text, spans):
  """Returns text with the given (start, end) spans replaced by spaces."""
  chars = list(text)
  for s, e in spans:
    chars[s:e] = " " * (e - s)
  return "".join(chars)


def _prep(instruction):
  """Blanks markdown bold markers (length preserving) but keeps glob "/**"."""
  return re.sub(r"(?<!/)\*\*", "  ", instruction)


def _scan(instruction, workdir="/app"):
  """Finds path mentions as (start, end, normalised_path) tuples in text order."""
  text = _prep(instruction)
  found = []
  text_nourl = _blank(text, [m.span() for m in _URL_RE.finditer(text)])
  quoted_spans = []
  for m in _QUOTED_RE.finditer(text_nourl):
    body = m.group(2)
    if " " in body and _SPACED_PATH_RE.match(body):
      found.append((m.start(2), m.end(2), body))
      quoted_spans.append(m.span())
  scan_text = _blank(text_nourl, quoted_spans)
  for m in _PATH_RE.finditer(scan_text):
    s, e = m.span(1)
    before, after = scan_text[s - 1:s] if s else "", scan_text[e:e + 1]
    if before == "*" and s >= 2 and re.match(r"[\w/.*-]", scan_text[s - 2]):
      continue  # glob such as data/*/x.csv
    if after == "*" and re.match(r"[\w/.*-]", scan_text[e + 1:e + 2] or " "):
      continue
    found.append((s, e, m.group(1)))
  out = []
  for s, e, raw in sorted(found):
    first = raw.split("/")[0]
    if "/" in raw and not raw.startswith(("/", ".", "~")) and _DOMAIN_RE.match(first):
      continue  # github.com/foo/bar.py
    if raw.startswith("~/"):
      norm = raw
    elif raw.startswith("/"):
      norm = posixpath.normpath(raw)
    else:
      norm = posixpath.normpath(posixpath.join(workdir, raw))
    out.append((s, e, norm))
  return out


def extract_paths(instruction, workdir="/app"):
  """Finds candidate deliverable file paths mentioned in a task instruction.

  Args:
    instruction: Task instruction text.
    workdir: Directory that relative paths are resolved against.

  Returns:
    Normalised absolute paths (posix) in first-seen order without duplicates.
    A leading "~/" is kept as is. Input and output files are not told apart.
  """
  seen = []
  for _, _, norm in _scan(instruction, workdir):
    if norm not in seen:
      seen.append(norm)
  return seen


def _mention_class(text, s, e):
  """Classifies one mention as "out", "in" or None (unsure) from nearby words."""
  lo, hi = max(0, s - 120), min(len(text), e + 120)
  full = (lo, hi)
  for m in _SENT_RE.finditer(text, lo, hi):
    if m.end() <= s:
      lo = m.end()
    elif m.start() >= e:
      hi = m.start() + 1
      break
  for a, b in ((lo, hi), full):
    kws = [(m.start(), m.end(), "out" if m.group("out") else "in")
           for m in _KW_RE.finditer(text, a, b)]
    inside = [k for k in kws if k[0] >= s and k[1] <= e]
    if inside:
      return inside[0][2]
    before = [k for k in kws if k[1] <= s]
    if before:
      return max(before, key=lambda k: k[1])[2]
    after = [k for k in kws if k[0] >= e]
    if after:
      return min(after, key=lambda k: k[0])[2]
  return None


def likely_outputs(instruction, paths, workdir="/app"):
  """Keeps the paths that look like deliverables rather than inputs.

  A path is dropped only when every mention of it sits next to input words
  (read, see, attached, provided, input, given, reference, use) and no output
  word is closer. Unsure cases are kept.

  Args:
    instruction: Task instruction text.
    paths: Candidate paths, normally from extract_paths.
    workdir: Directory used when the paths were extracted.

  Returns:
    The kept paths in their original order.
  """
  text = _prep(instruction)
  classes = {}
  for s, e, norm in _scan(instruction, workdir):
    classes.setdefault(norm, []).append(_mention_class(text, s, e))
  kept = []
  for p in paths:
    cls = classes.get(p)
    if not cls or any(c != "in" for c in cls):
      kept.append(p)
  return kept


CHECK_SCRIPT = r'''
import base64, csv, io, json, os, re, stat, subprocess, sys, time, zipfile
PH = re.compile(r"\bTODO\b|\bTBD\b|lorem ipsum|\[insert", re.I)
TEXTLIKE = ("md", "txt", "html", "xml", "yaml", "yml", "tex", "py", "csv")
OFFICE = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml",
          "xlsm": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
SCAN = 2 * 1024 * 1024
def head(p, n, end=False):
  with open(p, "rb") as f:
    if end:
      f.seek(0, 2)
      f.seek(max(0, f.tell() - n))
    return f.read(n)
def tail(p, n):
  return head(p, n, True)
def decode(b, truncated):
  try:
    return b.decode("utf-8-sig")
  except UnicodeDecodeError as e:
    if truncated and e.start >= len(b) - 4:
      return b[:e.start].decode("utf-8-sig", "replace")
  return b.decode("latin-1")
def warn(text):
  m = PH.search(text)
  return "contains placeholder text: '%s'" % m.group(0) if m else None
def v_zip(p, size, kind):
  with zipfile.ZipFile(p) as z:
    names = set(z.namelist())
    if kind in OFFICE:
      if "[Content_Types].xml" not in names:
        return False, "not a valid %s (no [Content_Types].xml)" % kind
      if OFFICE[kind] not in names:
        return False, "not a valid %s (no %s)" % (kind, OFFICE[kind])
    if size <= 8 * 1024 * 1024:
      bad = z.testzip()
      if bad:
        return False, "corrupt zip member: " + bad
    part = {"docx": "word/document.xml", "xlsx": "xl/sharedStrings.xml",
            "xlsm": "xl/sharedStrings.xml"}.get(kind)
    if part and part in names:
      xml = z.open(part).read(SCAN).decode("utf-8", "replace")
      xml = re.sub(r"<[^>]+>", "", re.sub(r"</(w:p|si)>", " ", xml))
      return True, warn(xml)
  return True, None
def v_pdf(p, size, kind):
  if head(p, 5) != b"%PDF-":
    return False, "not a PDF (missing %PDF- header)"
  if b"%%EOF" not in tail(p, 2048):
    return False, "PDF truncated (no %%EOF in last 2 KB)"
  return True, None
def v_json(p, size, kind):
  if size > 64 * 1024 * 1024:
    first = head(p, 4096).lstrip(b"\xef\xbb\xbf \t\r\n")[:1]
    return (True, None) if first in (b"{", b"[") else (False, "not JSON")
  with open(p, "rb") as f:
    json.loads(decode(f.read(), False))
  return True, None
def v_text(p, size, kind):
  text = decode(head(p, SCAN), size > SCAN)
  if not text.strip():
    return False, "blank (only whitespace)"
  if kind == "csv":
    csv.field_size_limit(1 << 24)
    if not any(any(c.strip() for c in row) for row in csv.reader(io.StringIO(text))):
      return False, "csv has no rows"
  if kind == "py" and size <= SCAN:
    try:
      compile(text, p, "exec")
    except SyntaxError as e:
      return False, "python syntax error at line %s: %s" % (e.lineno, e.msg)
  return True, warn(text)
def v_ifc(p, size, kind):
  if not head(p, 4096).lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"ISO-10303-21"):
    return False, "not an IFC/STEP file (no ISO-10303-21 header)"
  if kind == "ifc" and b"END-ISO-10303-21" not in tail(p, 8192):
    return False, "IFC truncated (no END-ISO-10303-21)"
  if kind != "ifc" or size <= 200:
    return True, None
  try:
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.placement
    import ifcopenshell.util.unit
    import ifcopenshell.validate
  except Exception:
    return True, None
  try:
    model = ifcopenshell.open(p)
  except Exception as e:
    return False, ("ifcopenshell cannot open IFC: %s" % e)[:200]
  try:
    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(model, logger, express_rules=True)
    if logger.statements:
      first = str(logger.statements[0].get("message", logger.statements[0]))[:120]
      return False, "IFC express_rules failed (%d error(s), first: %s)" % (
          len(logger.statements), first)
  except Exception:
    pass
  try:
    unit_scale = float(ifcopenshell.util.unit.calculate_unit_scale(model) or 1.0)
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    skip = ("IfcSpatialStructureElement", "IfcOpeningElement", "IfcFeatureElement")
    prods = [e for e in model.by_type("IfcProduct")
             if e.Representation and not any(e.is_a(s) for s in skip)]
    if prods:
      t0 = time.monotonic()
      lo = [float("inf")] * 3
      hi = [float("-inf")] * 3
      plo = [float("inf")] * 3
      phi = [float("-inf")] * 3
      n_geom = 0
      n_placed = 0
      for prod in prods[:400]:
        if time.monotonic() - t0 > 12.0:
          break
        try:
          shp = ifcopenshell.geom.create_shape(settings, prod)
          v = shp.geometry.verts
          if not v or len(v) < 3:
            continue
          xs, ys, zs = v[0::3], v[1::3], v[2::3]
          lo[0] = min(lo[0], min(xs)); hi[0] = max(hi[0], max(xs))
          lo[1] = min(lo[1], min(ys)); hi[1] = max(hi[1], max(ys))
          lo[2] = min(lo[2], min(zs)); hi[2] = max(hi[2], max(zs))
          n_geom += 1
          if prod.ObjectPlacement:
            mat = ifcopenshell.util.placement.get_local_placement(prod.ObjectPlacement)
            px, py, pz = float(mat[0][3]) * unit_scale, float(mat[1][3]) * unit_scale, float(mat[2][3]) * unit_scale
            plo[0] = min(plo[0], px); phi[0] = max(phi[0], px)
            plo[1] = min(plo[1], py); phi[1] = max(phi[1], py)
            plo[2] = min(plo[2], pz); phi[2] = max(phi[2], pz)
            n_placed += 1
        except Exception:
          continue
      if n_geom == 0:
        return False, "IFC has %d geometric products but 0 valid tessellated shapes" % len(prods)
      dx, dy, dz = hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]
      if n_geom >= 5 and max(dx, dy, dz) < 0.1:
        return False, (
            "IFC world geometry collapsed (span %.4f x %.4f x %.4f m, unit_scale=%g): "
            "likely unit/placement mismatch" % (dx, dy, dz, unit_scale)
        )
      if n_placed >= 5:
        pdx, pdy, pdz = phi[0] - plo[0], phi[1] - plo[1], phi[2] - plo[2]
        if 1e-6 < max(pdx, pdy, pdz) < 0.1 and max(dx, dy, dz) > 1.0:
          return False, (
              "IFC ObjectPlacement translations collapsed (placement span %.4f x %.4f x %.4f m "
              "vs geometry span %.2f x %.2f x %.2f m, unit_scale=%g): likely metre values "
              "written into raw IfcCartesianPoint under MILLI METRE project units"
              % (pdx, pdy, pdz, dx, dy, dz, unit_scale)
          )
  except Exception:
    pass
  try:
    clash_code = (
        "import json, sys, ifcopenshell, ifcopenshell.geom\n"
        "m = ifcopenshell.open(sys.argv[1])\n"
        "elems = [e for e in m.by_type('IfcElement') "
        "if e.Representation and not e.is_a('IfcFeatureElement')]\n"
        "if len(elems) > 600 or len(elems) < 2:\n"
        "  print('[]'); raise SystemExit(0)\n"
        "s = ifcopenshell.geom.settings()\n"
        "tree = ifcopenshell.geom.tree()\n"
        "it = ifcopenshell.geom.iterator(s, m, 1, include=elems)\n"
        "if it.initialize():\n"
        "  while True:\n"
        "    tree.add_element(it.get())\n"
        "    if not it.next(): break\n"
        "by_gid = {e.GlobalId: e for e in elems}\n"
        "skip = ('IfcSlab', 'IfcCovering')\n"
        "found = {}\n"
        "for res in (\n"
        "  tree.clash_intersection_many(elems, elems, tolerance=0.002, check_all=False),\n"
        "  tree.clash_collision_many(elems, elems, allow_touching=False),\n"
        "):\n"
        "  for c in res:\n"
        "    a_id, b_id = c.a.get_argument(0), c.b.get_argument(0)\n"
        "    ea, eb = by_gid.get(a_id), by_gid.get(b_id)\n"
        "    if ea and eb and (any(ea.is_a(t) for t in skip) or any(eb.is_a(t) for t in skip)):\n"
        "      continue\n"
        "    k = tuple(sorted((a_id, b_id)))\n"
        "    if k not in found:\n"
        "      found[k] = '%s x %s' % (c.a.get_argument(2) or c.a.is_a(), c.b.get_argument(2) or c.b.is_a())\n"
        "print(json.dumps(list(found.values())[:25]))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", clash_code, p],
        capture_output=True, text=True, timeout=25,
    )
    if proc.returncode == 0 and proc.stdout.strip():
      clashes = json.loads(proc.stdout.strip().splitlines()[-1])
      if clashes:
        sample = "; ".join(clashes[:8])
        return False, (
            "IFC 3D clash check found %d colliding/touching pair(s) "
            "(clash_intersection_many + clash_collision_many(allow_touching=False)): %s"
            % (len(clashes), sample)
        )
  except Exception:
    pass
  return True, None
def v_dxf(p, size, kind):
  if b"SECTION" not in head(p, 262144):
    return False, "DXF has no SECTION marker"
  if b"EOF" not in tail(p, 8192):
    return False, "DXF has no EOF marker (truncated?)"
  return True, None
def v_image(p, size, kind):
  if kind == "png":
    ok = head(p, 8) == b"\x89PNG\r\n\x1a\n"
  elif kind == "svg":
    ok = b"<svg" in head(p, 262144).lower()
  else:
    ok = head(p, 2) == b"\xff\xd8"
  return ok, None if ok else "not a valid %s (bad signature)" % kind
VALID = {"docx": v_zip, "xlsx": v_zip, "xlsm": v_zip, "pptx": v_zip, "zip": v_zip,
         "pdf": v_pdf, "json": v_json, "ipynb": v_json, "geojson": v_json,
         "ifc": v_ifc, "step": v_ifc, "stp": v_ifc, "dxf": v_dxf,
         "png": v_image, "jpg": v_image, "jpeg": v_image, "svg": v_image}
for _k in TEXTLIKE:
  VALID.setdefault(_k, v_text)
def check(p):
  ext = os.path.splitext(p)[1].lstrip(".").lower()
  r = {"path": p, "exists": False, "is_dir": False, "size": 0, "mtime": 0.0,
       "kind": ext or "unknown", "ok": False, "problem": "missing"}
  try:
    q = os.path.expanduser(p)
    st = os.stat(q)
  except (FileNotFoundError, NotADirectoryError):
    return r
  except Exception as e:
    r["problem"] = ("cannot stat: %s: %s" % (type(e).__name__, e))[:200]
    return r
  r.update(exists=True, size=int(st.st_size), mtime=float(st.st_mtime))
  if stat.S_ISDIR(st.st_mode):
    r.update(is_dir=True, kind="dir", problem="is a directory")
  elif not stat.S_ISREG(st.st_mode):
    r["problem"] = "not a regular file"
  elif st.st_size == 0:
    r["problem"] = "empty"
  else:
    try:
      fn = VALID.get(ext)
      ok, problem = fn(q, st.st_size, ext) if fn else (True, None)
      r.update(ok=bool(ok), problem=problem)
    except PermissionError as e:
      r.update(ok=False, problem="unreadable: %s" % e)
    except Exception as e:
      r.update(ok=False, problem=("invalid %s: %s: %s" % (ext, type(e).__name__, e))[:200])
  return r
def main():
  try:
    paths = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
  except Exception:
    paths = []
  out = []
  for p in paths:
    try:
      out.append(check(p))
    except Exception as e:
      out.append({"path": str(p), "exists": False, "is_dir": False, "size": 0,
                  "mtime": 0.0, "kind": "unknown", "ok": False,
                  "problem": ("checker error: %s" % e)[:200]})
  sys.stdout.write(json.dumps(out) + "\n")
main()
'''


def python_args(paths):
  """Returns the interpreter arguments ["-c", bootstrap, base64_json_paths].

  Shared by build_check_command and the tests, so the same bootstrap (script
  and path list both base64-encoded) runs in both places.
  """
  script_b64 = base64.b64encode(CHECK_SCRIPT.encode("ascii")).decode("ascii")
  paths_b64 = base64.b64encode(json.dumps(list(paths)).encode("utf-8")).decode("ascii")
  boot = 'import base64;exec(base64.b64decode("%s"))' % script_b64
  return ["-c", boot, paths_b64]


def _sq(s):
  """Single-quotes a string for POSIX sh."""
  return "'" + s.replace("'", "'\\''") + "'"


_FALLBACK_LOOP = r"""printf '['
_s=''
while [ $# -ge 2 ]; do
  _p=$1; _j=$2; shift 2
  _e=false; _d=false; _z=0; _m=0; _ok=false; _pr='"missing"'
  if [ -d "$_p" ]; then
    _e=true; _d=true; _pr='"is a directory"'
  elif [ -e "$_p" ]; then
    _e=true
    _z=$(wc -c < "$_p" 2>/dev/null | tr -d '[:space:]')
    case $_z in ''|*[!0-9]*) _z=0;; esac
    _m=$(stat -c %Y -- "$_p" 2>/dev/null)
    case $_m in ''|*[!0-9]*) _m=0;; esac
    if [ "$_z" -gt 0 ]; then _ok=true; _pr=null; else _pr='"empty"'; fi
  fi
  printf '%s{"path":%s,"exists":%s,"is_dir":%s,"size":%s,"mtime":%s,"kind":"unknown","ok":%s,"problem":%s}' "$_s" "$_j" "$_e" "$_d" "$_z" "$_m" "$_ok" "$_pr"
  _s=,
done
printf ']\n'"""


def build_fallback_command(paths):
  """Builds the POSIX sh fallback used without python3.

  Returns:
    A snippet that prints one JSON line in the CHECK_SCRIPT shape, with kind
    "unknown" and ok = (size > 0).
  """
  args = " ".join(_sq(p) + " " + _sq(json.dumps(p)) for p in paths)
  return "set -- %s\n%s" % (args, _FALLBACK_LOOP) if args else "set --\n" + _FALLBACK_LOOP


def build_check_command(paths):
  """Builds the bash command that checks the given paths inside the container.

  Output is a single JSON line: a list of {"path", "exists", "is_dir", "size",
  "mtime", "kind", "ok", "problem"}. Uses python3 when present and falls back
  to a POSIX sh loop otherwise (also when python3 exits non-zero).

  Args:
    paths: Absolute paths to check.

  Returns:
    A command string for `bash -c`.
  """
  py = " ".join(_sq(a) for a in python_args(paths))
  return "if command -v python3 >/dev/null 2>&1 && python3 %s 2>/dev/null; then :; else\n%s\nfi" % (
    py, build_fallback_command(paths))


snapshot_command = build_check_command


def parse_check_output(output):
  """Extracts the checker's result list from raw command output.

  Args:
    output: Combined stdout/stderr of the check command.

  Returns:
    List of result dicts (last valid JSON line wins), or [] on failure.
  """
  dec = json.JSONDecoder()
  for line in reversed((output or "").splitlines()):
    line = line.strip()
    idx = 0 if line.startswith("[") else line.find('[{"path"')
    if idx < 0:
      continue
    try:
      data, _ = dec.raw_decode(line, idx)
    except ValueError:
      continue
    if isinstance(data, list) and all(isinstance(x, dict) and "path" in x for x in data):
      return data
  return []


def describe_problems(results, baseline=None):
  """Lists deliverable problems as a numbered, model-actionable text.

  Args:
    results: Current check results (parse_check_output output).
    baseline: Optional results taken at task start. A path that existed then
      with identical size and mtime now is reported as not updated.

  Returns:
    "" when everything is fine, otherwise "1. ...\n2. ..." lines.
  """
  base = {b.get("path"): b for b in (baseline or []) if isinstance(b, dict)}
  lines = []
  for r in results:
    path, problem = r.get("path", "?"), r.get("problem") or ""
    if not r.get("exists"):
      msg = "missing \u2014 the task asks for this file; create it there."
    elif r.get("is_dir"):
      msg = "is a directory \u2014 the deliverable must be a file at this exact path."
    elif problem == "empty":
      msg = "empty (0 bytes) \u2014 write the real content to it."
    elif not r.get("ok"):
      msg = "%s \u2014 fix or regenerate this file." % problem
    elif problem:
      msg = "%s \u2014 replace it with final content." % problem
    else:
      b = base.get(path)
      same = (b and b.get("exists") and b.get("size") == r.get("size")
              and b.get("mtime") and r.get("mtime")
              and abs(b["mtime"] - r["mtime"]) < 1e-3)
      if not same:
        continue
      msg = ("unchanged since the task started \u2014 if this is a deliverable "
             "you must update it, it was not updated.")
    lines.append("%d. %s: %s" % (len(lines) + 1, path, msg))
  return "\n".join(lines)


def deliverable_summary(results):
  """One line per existing deliverable, "path (kind, N KB)", for the final message.

  Args:
    results: Check results.

  Returns:
    Newline-joined lines; "" if no file exists. Files failing the format check
    carry the problem text inside the parentheses.
  """
  lines = []
  for r in results:
    if not r.get("exists") or r.get("is_dir"):
      continue
    size = r.get("size") or 0
    sz = "%d B" % size if size < 1024 else "%d KB" % round(size / 1024.0)
    extra = "" if r.get("ok") and not r.get("problem") else ", " + (r.get("problem") or "check failed")
    lines.append("%s (%s, %s%s)" % (r.get("path"), r.get("kind", "unknown"), sz, extra))
  return "\n".join(lines)
