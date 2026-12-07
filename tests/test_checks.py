"""Tests for checks.py (deliverable guard)."""

import ast
import base64
import json
import shlex
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checks  # noqa: E402
from checks import (  # noqa: E402
  build_check_command, build_fallback_command, deliverable_summary,
  describe_problems, extract_paths, likely_outputs, parse_check_output,
  python_args,
)


# ---------------------------------------------------------------- extract_paths

def test_absolute_path_with_trailing_period():
  text = "Save the memo as /app/output/settlement_memo.docx."
  assert extract_paths(text) == ["/app/output/settlement_memo.docx"]


def test_backticked_relative_path_resolved_against_workdir():
  text = "Please write `deliverables/cable_schedule.xlsx` when done."
  assert extract_paths(text) == ["/app/deliverables/cable_schedule.xlsx"]
  assert extract_paths(text, workdir="/work/") == ["/work/deliverables/cable_schedule.xlsx"]


def test_two_paths_in_one_sentence():
  text = "Produce outputs/report.pdf and outputs/calc.xlsx, then stop."
  assert extract_paths(text) == ["/app/outputs/report.pdf", "/app/outputs/calc.xlsx"]


def test_update_existing_drawing_with_dash_and_digits():
  text = "update the drawing drawings/S-201_rev3.dxf with the new beam"
  assert extract_paths(text) == ["/app/drawings/S-201_rev3.dxf"]


def test_markdown_bold_parens_quotes_and_punctuation():
  text = ("Deliver **/app/out/a.md**; see (/app/in/spec.pdf), also \"b.json\": and 'c.csv'. "
          "Finally *notes.txt*!")
  assert extract_paths(text) == [
    "/app/out/a.md", "/app/in/spec.pdf", "/app/b.json", "/app/c.csv", "/app/notes.txt"]


def test_urls_are_ignored():
  text = ("See https://example.com/files/spec.pdf and http://x.org/a.csv or www.foo.org/z.pdf "
          "or github.com/foo/bar.py; save to out.csv")
  assert extract_paths(text) == ["/app/out.csv"]


def test_globs_and_directories_are_ignored():
  text = "Read /app/data/*.csv and data/*/x.csv, results in /app/output/ and report_*.pdf"
  assert extract_paths(text) == []


def test_duplicates_removed_in_first_seen_order():
  text = "Write /app/o/a.txt. Then copy o/a.txt to /app/o/b.txt and finally ./o/a.txt."
  assert extract_paths(text) == ["/app/o/a.txt", "/app/o/b.txt"]


def test_normalisation_and_parent_dirs():
  text = "use ./out/../out/a.txt and ../tmp/x.log"
  assert extract_paths(text, workdir="/app/work") == ["/app/work/out/a.txt", "/app/tmp/x.log"]


def test_extension_is_case_insensitive_and_kept():
  assert extract_paths("export Report.PDF and MODEL.IFC") == ["/app/Report.PDF", "/app/MODEL.IFC"]


def test_quoted_path_with_spaces():
  text = 'Save as "/app/out/Final Memo.docx" and `Cable Schedule.xlsx`.'
  assert extract_paths(text) == ["/app/out/Final Memo.docx", "/app/Cable Schedule.xlsx"]


def test_unknown_extensions_and_lookalikes_ignored():
  text = "e.g. i.e. version 3.12, file.txt.bak, archive.tar.gz, reportlab.pdfgen, x.mdx, node.js"
  assert extract_paths(text) == []


def test_markdown_list_of_deliverables():
  text = "Deliverables:\n- `outputs/a.csv`\n- `outputs/b.json`\n- outputs/c.geojson\n"
  assert extract_paths(text) == [
    "/app/outputs/a.csv", "/app/outputs/b.json", "/app/outputs/c.geojson"]


def test_env_var_prefix_is_not_a_path():
  assert extract_paths("write to $OUT/x.pdf or ${OUT}/y.pdf") == []


# -------------------------------------------------------------- likely_outputs

def _likely(text):
  return likely_outputs(text, extract_paths(text))


def test_likely_outputs_drops_read_input():
  text = "Read the data in /app/data/loads.csv and write the report to /app/out/report.xlsx."
  assert _likely(text) == ["/app/out/report.xlsx"]


def test_likely_outputs_sentence_split():
  text = ("The attached specification /app/in/spec.pdf is provided for reference. "
          "Save the memo as /app/out/memo.docx.")
  assert _likely(text) == ["/app/out/memo.docx"]


def test_likely_outputs_keeps_update_and_unsure():
  assert _likely("update the drawing drawings/S-201_rev3.dxf") == ["/app/drawings/S-201_rev3.dxf"]
  assert _likely("Check /app/x.dxf for errors.") == ["/app/x.dxf"]


def test_likely_outputs_headed_lists():
  text = "Inputs:\n- /app/data/a.csv\nDeliverables:\n- /app/out/b.xlsx\n"
  assert _likely(text) == ["/app/out/b.xlsx"]


def test_likely_outputs_keeps_path_with_any_output_mention():
  text = "Use /app/f.xlsx as the starting point. At the end, save the final version to /app/f.xlsx."
  assert _likely(text) == ["/app/f.xlsx"]


def test_likely_outputs_directory_hint_and_semicolon():
  text = "See /app/inputs/q.csv; produce /app/outputs/q.pdf"
  assert _likely(text) == ["/app/outputs/q.pdf"]


def test_likely_outputs_unknown_path_kept():
  assert likely_outputs("nothing here", ["/app/other.txt"]) == ["/app/other.txt"]


# ---------------------------------------------------------- container checker

def run_check(paths):
  """Runs CHECK_SCRIPT through the same bootstrap the container command uses."""
  proc = subprocess.run([sys.executable] + python_args([str(p) for p in paths]),
                        capture_output=True, text=True, timeout=60)
  assert proc.returncode == 0, proc.stderr
  assert len(proc.stdout.strip().splitlines()) == 1
  return {r["path"]: r for r in parse_check_output(proc.stdout)}


def make_zip(path, members):
  with zipfile.ZipFile(path, "w") as z:
    for name, data in members.items():
      z.writestr(name, data)
  return path


@pytest.fixture
def d(tmp_path):
  return tmp_path


def test_result_shape(d):
  f = d / "a.txt"
  f.write_text("hello")
  r = run_check([f])[str(f)]
  assert set(r) == {"path", "exists", "is_dir", "size", "mtime", "kind", "ok", "problem"}
  assert (r["exists"], r["is_dir"], r["size"], r["kind"], r["ok"], r["problem"]) == (
    True, False, 5, "txt", True, None)
  assert r["mtime"] == pytest.approx(f.stat().st_mtime)


def test_missing_empty_directory(d):
  empty = d / "e.docx"
  empty.write_bytes(b"")
  sub = d / "sub"
  sub.mkdir()
  res = run_check([d / "nope.pdf", empty, sub])
  assert (res[str(d / "nope.pdf")]["exists"], res[str(d / "nope.pdf")]["problem"]) == (False, "missing")
  assert res[str(empty)]["ok"] is False and res[str(empty)]["problem"] == "empty"
  assert res[str(sub)]["ok"] is False and res[str(sub)]["problem"] == "is a directory"
  assert res[str(sub)]["is_dir"] is True


def test_office_files(d):
  good = make_zip(d / "good.docx", {
    "[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document><w:p>Hello</w:p></w:document>"})
  notzip = d / "fake.docx"
  notzip.write_text("just text, not a zip")
  nodoc = make_zip(d / "nodoc.docx", {"[Content_Types].xml": "<Types/>", "x.txt": "a"})
  noct = make_zip(d / "noct.xlsx", {"xl/workbook.xml": "<workbook/>"})
  xlsx = make_zip(d / "ok.xlsx", {"[Content_Types].xml": "<T/>", "xl/workbook.xml": "<workbook/>"})
  pptx = make_zip(d / "ok.pptx", {"[Content_Types].xml": "<T/>", "ppt/presentation.xml": "<p/>"})
  res = run_check([good, notzip, nodoc, noct, xlsx, pptx])
  assert res[str(good)]["ok"] and res[str(good)]["problem"] is None
  assert not res[str(notzip)]["ok"] and "zip" in res[str(notzip)]["problem"].lower()
  assert not res[str(nodoc)]["ok"] and "word/document.xml" in res[str(nodoc)]["problem"]
  assert not res[str(noct)]["ok"] and "Content_Types" in res[str(noct)]["problem"]
  assert res[str(xlsx)]["ok"] and res[str(pptx)]["ok"]


def test_docx_placeholder_warning(d):
  f = make_zip(d / "memo.docx", {
    "[Content_Types].xml": "<T/>",
    "word/document.xml": "<w:p><w:r><w:t>Dear [insert client name]</w:t></w:r></w:p>"})
  r = run_check([f])[str(f)]
  assert r["ok"] is True and "placeholder" in r["problem"]


def test_pdf(d):
  good = d / "good.pdf"
  good.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")
  nohdr = d / "nohdr.pdf"
  nohdr.write_bytes(b"hello\n%%EOF\n")
  trunc = d / "trunc.pdf"
  trunc.write_bytes(b"%PDF-1.4\n" + b"x" * 5000)
  big = d / "big.pdf"
  big.write_bytes(b"%PDF-1.7\n" + b"\0" * (6 * 1024 * 1024) + b"\n%%EOF")
  res = run_check([good, nohdr, trunc, big])
  assert res[str(good)]["ok"]
  assert not res[str(nohdr)]["ok"] and "header" in res[str(nohdr)]["problem"]
  assert not res[str(trunc)]["ok"] and "EOF" in res[str(trunc)]["problem"]
  assert res[str(big)]["ok"]


def test_json_family(d):
  ok = d / "ok.json"
  ok.write_text('{"a": [1, 2]}', encoding="utf-8-sig")
  bad = d / "bad.json"
  bad.write_text('{"a": ')
  nb = d / "n.ipynb"
  nb.write_text('{"cells": [], "nbformat": 4}')
  geo = d / "g.geojson"
  geo.write_text("not json")
  res = run_check([ok, bad, nb, geo])
  assert res[str(ok)]["ok"] and res[str(nb)]["ok"]
  assert not res[str(bad)]["ok"] and "invalid json" in res[str(bad)]["problem"]
  assert not res[str(geo)]["ok"]


def test_csv(d):
  ok = d / "ok.csv"
  ok.write_text("a,b\n1,2\n")
  header_only = d / "h.csv"
  header_only.write_text("a,b\n")
  blank = d / "blank.csv"
  blank.write_text("\n  \n")
  commas = d / "commas.csv"
  commas.write_text(",,\n,,\n")
  latin = d / "latin.csv"
  latin.write_bytes("name,val\ncaf\xe9,1\n".encode("latin-1"))
  res = run_check([ok, header_only, blank, commas, latin])
  assert res[str(ok)]["ok"] and res[str(header_only)]["ok"] and res[str(latin)]["ok"]
  assert not res[str(blank)]["ok"] and not res[str(commas)]["ok"]


def test_ifc_step_dxf(d):
  ifc = d / "m.ifc"
  ifc.write_text("\n ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
  ifc_trunc = d / "t.ifc"
  ifc_trunc.write_text("ISO-10303-21;\nHEADER;\nDATA;\n#1=IFCWALL();\n")
  ifc_bad = d / "b.ifc"
  ifc_bad.write_text("hello")
  step = d / "p.step"
  step.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\n")
  dxf = d / "a.dxf"
  dxf.write_text("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
  dxf_bad = d / "b.dxf"
  dxf_bad.write_text("0\nSECTION\n2\nENTITIES\n")
  res = run_check([ifc, ifc_trunc, ifc_bad, step, dxf, dxf_bad])
  assert res[str(ifc)]["ok"] and res[str(step)]["ok"] and res[str(dxf)]["ok"]
  assert not res[str(ifc_trunc)]["ok"] and "END-ISO" in res[str(ifc_trunc)]["problem"]
  assert not res[str(ifc_bad)]["ok"]
  assert not res[str(dxf_bad)]["ok"] and "EOF" in res[str(dxf_bad)]["problem"]


def test_images_and_zip(d):
  png = d / "a.png"
  png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 20)
  badpng = d / "b.png"
  badpng.write_bytes(b"GIF89a")
  jpg = d / "a.jpg"
  jpg.write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 10)
  badjpeg = d / "b.jpeg"
  badjpeg.write_bytes(b"nope")
  svg = d / "a.svg"
  svg.write_text('<?xml version="1.0"?>\n<SVG xmlns="http://www.w3.org/2000/svg"></SVG>')
  badsvg = d / "b.svg"
  badsvg.write_text("<html></html>")
  z = make_zip(d / "a.zip", {"x.txt": "1"})
  badzip = d / "b.zip"
  badzip.write_bytes(b"PK\x03\x04garbage")
  res = run_check([png, badpng, jpg, badjpeg, svg, badsvg, z, badzip])
  for good in (png, jpg, svg, z):
    assert res[str(good)]["ok"], res[str(good)]
  for bad in (badpng, badjpeg, badsvg, badzip):
    assert not res[str(bad)]["ok"] and res[str(bad)]["problem"]


def test_text_like_placeholder_and_blank(d):
  ok = d / "ok.md"
  ok.write_text("# Title\nAll done.\n")
  todo = d / "todo.md"
  todo.write_text("# Memo\nTODO: fill in settlement values\n")
  lorem = d / "l.txt"
  lorem.write_text("Lorem Ipsum dolor sit amet")
  ins = d / "i.html"
  ins.write_text("<p>[Insert date]</p>")
  tbd = d / "t.yaml"
  tbd.write_text("cost: TBD\n")
  blank = d / "blank.txt"
  blank.write_text(" \n\t\n")
  py_ok = d / "ok.py"
  py_ok.write_text("x = 1 + 2\n")
  py_bad = d / "bad.py"
  py_bad.write_text("def broken(:\n  pass\n")
  res = run_check([ok, todo, lorem, ins, tbd, blank, py_ok, py_bad])
  assert res[str(ok)]["ok"] and res[str(ok)]["problem"] is None
  for p in (todo, lorem, ins, tbd):
    assert res[str(p)]["ok"] is True
    assert res[str(p)]["problem"].startswith("contains placeholder text")
  assert not res[str(blank)]["ok"]
  assert res[str(py_ok)]["ok"] and res[str(py_ok)]["problem"] is None
  assert not res[str(py_bad)]["ok"] and "syntax error" in res[str(py_bad)]["problem"]


def test_unknown_extension_and_odd_paths(d):
  dwg = d / "plan.dwg"
  dwg.write_bytes(b"AC1027\0\0")
  noext = d / "README"
  noext.write_text("x")
  spaced = d / "my 'odd' dir" / "Final Memo.txt"
  spaced.parent.mkdir()
  spaced.write_text("content")
  uni = d / "café.txt"
  uni.write_text("x")
  res = run_check([dwg, noext, spaced, uni, "bad\x00path.txt", ""])
  assert res[str(dwg)]["ok"] and res[str(dwg)]["kind"] == "dwg"
  assert res[str(noext)]["ok"] and res[str(noext)]["kind"] == "unknown"
  assert res[str(spaced)]["ok"] and res[str(uni)]["ok"]
  assert res["bad\x00path.txt"]["ok"] is False and res["bad\x00path.txt"]["problem"]


def test_empty_path_list():
  assert run_check([]) == {}


def test_check_script_is_ascii_and_python38_syntax():
  checks.CHECK_SCRIPT.encode("ascii")
  ast.parse(checks.CHECK_SCRIPT, feature_version=(3, 8))


# ------------------------------------------------------------------- commands

def test_python_args_roundtrip():
  paths = ["/app/a b.txt", "/app/it's.md", "/app/café.csv"]
  flag, boot, arg = python_args(paths)
  assert flag == "-c"
  assert json.loads(base64.b64decode(arg).decode("utf-8")) == paths
  assert "'" not in boot and "\n" not in boot


def test_build_check_command_structure_and_quoting():
  paths = ["/app/out/it's a file.docx", "/app/out/x y.xlsx"]
  cmd = build_check_command(paths)
  assert "command -v python3" in cmd and "base64" in cmd and "\nfi" in cmd
  assert cmd.startswith("if ") and cmd.rstrip().endswith("fi")
  first = cmd.splitlines()[0]
  toks = shlex.split(first.split("&&", 1)[1])
  assert toks[:2] == ["python3", "-c"]
  assert toks[2:4] == python_args(paths)[1:]


def test_fallback_command_with_spaces_and_single_quotes():
  paths = ["/app/my dir/it's here.docx", "/app/q\"uote.txt", "/app/plain.pdf"]
  fb = build_fallback_command(paths)
  first = fb.splitlines()[0]
  toks = shlex.split(first)
  assert toks[:2] == ["set", "--"]
  assert toks[2::2] == paths
  assert [json.loads(t) for t in toks[3::2]] == paths
  assert "wc -c" in fb and '"kind":"unknown"' in fb and "while [ $# -ge 2 ]" in fb
  assert build_fallback_command([]).startswith("set --\n")
  assert build_check_command(paths).count(fb) == 1


# --------------------------------------------------------- parse_check_output

SAMPLE = [{"path": "/app/a.txt", "exists": True, "is_dir": False, "size": 3, "mtime": 1.0,
           "kind": "txt", "ok": True, "problem": None}]


def test_parse_check_output_with_noise():
  out = "bash: warning: something\n" + json.dumps(SAMPLE) + "\ntrailing noise\n"
  assert parse_check_output(out) == SAMPLE
  assert parse_check_output("prefix junk " + json.dumps(SAMPLE)) == SAMPLE
  assert parse_check_output("[1, 2, 3]\n[not json]\n") == []


def test_parse_check_output_failures_and_last_wins():
  assert parse_check_output("") == []
  assert parse_check_output(None) == []
  assert parse_check_output("no json here\n{\"a\": 1}") == []
  other = [dict(SAMPLE[0], path="/app/b.txt")]
  assert parse_check_output(json.dumps(SAMPLE) + "\n" + json.dumps(other) + "\n") == other
  assert parse_check_output("[]\n") == []


# ------------------------------------------------------------ describe_problems

def rec(path, **kw):
  base = {"path": path, "exists": True, "is_dir": False, "size": 100, "mtime": 1000.0,
          "kind": path.rsplit(".", 1)[-1], "ok": True, "problem": None}
  base.update(kw)
  return base


def test_describe_problems_all_fine():
  assert describe_problems([rec("/app/a.docx")]) == ""
  assert describe_problems([]) == ""


def test_describe_problems_lists_each_issue():
  results = [
    rec("/app/out/memo.docx", exists=False, size=0, ok=False, problem="missing"),
    rec("/app/out/e.csv", size=0, ok=False, problem="empty"),
    rec("/app/out/dir", is_dir=True, ok=False, problem="is a directory"),
    rec("/app/out/bad.pdf", ok=False, problem="not a PDF (missing %PDF- header)"),
    rec("/app/out/t.md", problem="contains placeholder text: 'TODO'"),
    rec("/app/out/fine.json"),
  ]
  text = describe_problems(results)
  lines = text.splitlines()
  assert len(lines) == 5
  assert lines[0].startswith("1. /app/out/memo.docx: missing — the task asks for this file; create it there.")
  assert lines[1].startswith("2. /app/out/e.csv: empty")
  assert "directory" in lines[2] and "bad.pdf" in lines[3] and "not a PDF" in lines[3]
  assert lines[4].startswith("5. /app/out/t.md: contains placeholder text")
  assert "fine.json" not in text


def test_describe_problems_unchanged_since_baseline():
  base = [rec("/app/a.xlsx"), rec("/app/b.xlsx"), rec("/app/c.xlsx", exists=False, size=0, ok=False,
          problem="missing"), rec("/app/d.xlsx", mtime=0), rec("/app/gone.xlsx")]
  now = [rec("/app/a.xlsx"),                      # identical -> unchanged
         rec("/app/b.xlsx", mtime=2000.0),        # touched
         rec("/app/c.xlsx"),                      # newly created
         rec("/app/d.xlsx", mtime=0),             # no mtime information
         rec("/app/new.xlsx")]                    # not in baseline
  text = describe_problems(now, baseline=base)
  assert text.count("\n") == 0
  assert text.startswith("1. /app/a.xlsx: unchanged since the task started — if this is a deliverable you must update it, it was not updated.")
  assert describe_problems(now) == ""


def test_describe_problems_only_listed_paths_and_problem_wins():
  base = [rec("/app/a.xlsx"), rec("/app/other.xlsx")]
  assert describe_problems([rec("/app/b.xlsx")], baseline=base) == ""
  both = describe_problems([rec("/app/a.xlsx", ok=False, problem="empty", size=100)], baseline=base)
  assert "unchanged" not in both and both.startswith("1. /app/a.xlsx: ")


# ---------------------------------------------------------- deliverable_summary

def test_deliverable_summary():
  results = [
    rec("/app/out/memo.docx", size=20480, kind="docx"),
    rec("/app/out/tiny.txt", size=300, kind="txt"),
    rec("/app/out/missing.pdf", exists=False, size=0, ok=False, problem="missing", kind="pdf"),
    rec("/app/out/dir", is_dir=True, kind="dir"),
    rec("/app/out/bad.pdf", size=2048, kind="pdf", ok=False, problem="PDF truncated"),
  ]
  assert deliverable_summary(results).splitlines() == [
    "/app/out/memo.docx (docx, 20 KB)",
    "/app/out/tiny.txt (txt, 300 B)",
    "/app/out/bad.pdf (pdf, 2 KB, PDF truncated)",
  ]
  assert deliverable_summary([]) == ""


def test_snapshot_command_alias():
  assert checks.snapshot_command(["/app/a.txt"]) == build_check_command(["/app/a.txt"])
