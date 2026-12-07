"""Offline end-to-end tests: the whole harness against a fake model and a fake container.

No API key, no Docker. `FakeModel` plays the OpenAI endpoint (scripted per role:
planner, worker, verifier) and `FakeSession` plays the task container (a local
directory, commands through MinGit's sh.exe). See fakes.py for the details.

Every harness command (inventory, file check) costs about a second on the test
machine, so only the happy path and the guard path run them. The other scenarios
use `light=True`, which switches the inventory and the file check off the way the
PLE_INVENTORY=0 and PLE_CHECK=0 ablations do, and so run without any shell command.
"""

import json
import time
from types import SimpleNamespace

import pytest

import core
import serve
import taskbridge
from fakes import (
    message_text,
    reply_error,
    reply_text,
    reply_tools,
    run_async,
    tool_call,
)

TASK = "Using the files in inputs/, write the settlement memo to output/memo.md."
MEMO = (
    "# Settlement memo\n\n"
    "Predicted settlement under the footing: 18 mm (limit 25 mm).\n"
    "Governing report: soil_report_revB.md.\n"
)
MEMO_V2 = MEMO + "\nBearing capacity check: q_allow = 215 kPa >= q_applied = 160 kPa, margin 34 %.\n"
BUILT_IN_TOOLS = ["bash", "read_file", "view_image", "write_file", "edit_file"]
READ_ONLY_TOOLS = ["bash", "read_file", "view_image"]


def plan_reply(*paths, constraint="settlement <= 25 mm (code table 3)"):
  """A planner reply: Markdown, then the JSON block the harness reads."""
  block = {
      "deliverables": [
          {"path": p, "format": p.rsplit(".", 1)[-1], "contents": "the memo"} for p in paths
      ],
      "hard_constraints": [constraint],
      "governing_documents": ["inputs/soil_report_revB.md (latest revision)"],
  }
  return reply_text(
      "## Plan\nRead the soil report, compute the settlement, write the memo.\n\n"
      f"```json\n{json.dumps(block, indent=2)}\n```"
  )


@pytest.fixture
def env(make_session, fake_model, monkeypatch):
  """Builds a task container with input files, plus the scripted model."""

  def build(instruction=TASK, light=False, **session_kwargs):
    if light:
      monkeypatch.setattr(serve, "USE_INVENTORY", False)
      monkeypatch.setattr(serve, "USE_CHECK", False)
    session = make_session(instruction, **session_kwargs)
    session.put("inputs/soil_report_revA.md", "# Soil report rev A\nSuperseded. Bearing 150 kPa.\n")
    session.put("inputs/soil_report_revB.md", "# Soil report rev B\nGoverning. Bearing 215 kPa.\n")
    session.put("inputs/geotech_borehole_log.csv", "depth_m,spt_n\n1,8\n2,11\n3,15\n")
    return SimpleNamespace(
        session=session,
        model=fake_model,
        memo=f"{session.workdir}/output/memo.md",
    )

  return build


def write_memo(env, content=MEMO):
  return tool_call("write_file", path=env.memo, content=content)


# --------------------------------------------------------------- test doubles


def test_container_shim_and_paths(env):
  e = env()
  s = e.session
  s.put("inputs/note.txt", "hello\n")

  def run(command, timeout=60):
    return run_async(s.exec(command, timeout))

  version = run('python3 -c "import sys;print(sys.version)"')
  assert version["exit_code"] == 0 and version["output"].strip()[:1] == "3", version
  # Python resolves "/ple_e2e_x" against the drive root, so the path is the container's
  seen = run(f"python3 -c \"import os,sys;print(os.path.exists(sys.argv[1]))\" {s.workdir}/inputs/note.txt")
  assert seen["output"].strip() == "True", seen
  # cwd is the workdir, relative paths work for every tool
  rel = run("cat inputs/note.txt; echo rc=$?")
  assert "hello" in rel["output"] and "rc=0" in rel["output"], rel
  # MSYS tools see the same absolute path through the junction
  assert s.linked, "mklink /J failed; sh tools cannot see /ple_e2e_* paths"
  absolute = run(f"cat {s.workdir}/inputs/note.txt && find {s.workdir} -name '*.txt'")
  assert "hello" in absolute["output"] and "note.txt" in absolute["output"], absolute
  failed = run("python3 -c 'import sys;sys.exit(3)'")
  assert failed["exit_code"] == 3 and not failed["timed_out"]
  # MinGit's `sh -c` cuts a command at 8191 characters; FakeSession runs long ones from a file
  long = run("python3 -c 'print(len(\"" + "a" * 20000 + "\"))'")
  assert long["output"].strip() == "20000", long
  started = time.monotonic()
  slow = run("sleep 30", timeout=1)
  assert slow["timed_out"] and time.monotonic() - started < 10, slow


def test_fake_session_files(env):
  e = env()
  s = e.session
  path = f"{s.workdir}/out/a.bin"
  assert run_async(s.write_file(path, b"\x00\x01abc")) == 5
  assert run_async(s.write_file(path, "de", append=True)) == 7
  assert run_async(s.read_file(path)) == b"\x00\x01abcde"
  with pytest.raises(taskbridge.TaskError):
    run_async(s.read_file(f"{s.workdir}/missing.txt"))
  with pytest.raises(taskbridge.TaskError):
    run_async(s.write_file("/somewhere/else.txt", "x"))
  assert s.time_left() > 3000 and s.limits["exec_timeout_sec"] == 600 and s.mcp_servers == []


# ------------------------------------------------------------------ full runs


def test_happy_path(env):
  e = env()
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))
  m.script(
      "worker",
      reply_tools(write_memo(e)),
      reply_text("SUMMARY: wrote the settlement memo; settlement 18 mm, limit 25 mm."),
  )
  final = run_async(serve.solve(s))

  assert s.text(e.memo) == MEMO
  assert "SUMMARY: wrote the settlement memo" in final
  assert "Deliverables:" in final and e.memo in final and "(md," in final
  assert s.final_message.startswith("SUMMARY: wrote the settlement memo")

  assert len(m.of("planner")) == 1
  planner = m.of("planner")[0]
  assert planner.tool_names == READ_ONLY_TOOLS
  assert "## Inventory of the task's files" in planner.first_user
  assert "geotech_borehole_log.csv" in planner.first_user  # inventory-specific
  assert "soil_report_revA.md" in planner.first_user and "Possible revisions" in planner.first_user
  assert planner.first_user.startswith(f"## Task\n{TASK}")

  workers = m.of("worker")
  assert len(workers) == 2
  assert workers[0].tool_names == BUILT_IN_TOOLS
  assert "## Plan (from a planning engineer" in workers[0].first_user
  assert "## Inventory of the task's files" in workers[0].first_user
  assert f"- {e.memo}" in workers[0].first_user
  assert len(workers[1].user_texts) == 1  # no feedback was ever sent to the worker
  assert workers[1].tool_results and "now holds" in workers[1].tool_results[0]

  assert len(m.of("verifier")) == 1 and len(m.starts("verifier")) == 1
  verifier = m.of("verifier")[0]
  assert verifier.tool_names == READ_ONLY_TOOLS
  assert "SUMMARY: wrote the settlement memo" in verifier.first_user
  assert "## Plan and checklist" in verifier.first_user and "## Automatic file check" in verifier.first_user
  assert e.memo in verifier.first_user

  assert s.usages and all(u[0] == "fake-model" and u[1] > 0 for u in s.usages)
  assert not any("failed" in line for line in s.logs), s.logs
  assert m.pending("worker") == 0 and m.pending("planner") == 0


def test_guard_makes_the_worker_write_the_missing_file(env):
  e = env()
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))
  # round 1: a summary without the file; round 2: the file, written through bash and
  # the python3 shim, which also exercises the container path handling
  write_command = (
      "python3 -c \"import os;os.makedirs('{d}/output', exist_ok=True);"
      "open('{d}/output/memo.md','w').write('# Settlement memo\\nsettlement 18 mm\\n')\"; echo done"
  ).format(d=s.workdir)
  m.script(
      "worker",
      reply_text("SUMMARY-ONE: the memo is finished."),
      reply_tools(tool_call("bash", command=write_command)),
      reply_text("SUMMARY-TWO: the memo now exists."),
  )
  final = run_async(serve.solve(s))

  workers = m.of("worker")
  assert len(workers) == 3
  feedback = workers[1].last_user
  assert "The automatic file check found" in feedback
  assert e.memo in feedback and "missing" in feedback
  assert workers[2].tool_results[-1].startswith("exit code 0") and "done" in workers[2].tool_results[-1]
  assert "settlement 18 mm" in s.text(e.memo)
  assert "SUMMARY-TWO" in final and e.memo in final
  # round 1 skips the verifier while the file is missing; round 2 verifies the fix
  starts = m.starts("verifier")
  assert len(starts) == 1
  assert "Problems found" not in starts[0].first_user
  assert "SUMMARY-TWO" in starts[0].first_user


def test_verifier_gap_goes_back_to_the_worker(env):
  e = env(light=True)
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))
  m.script(
      "worker",
      reply_tools(write_memo(e)),
      reply_text("SUMMARY-ONE: memo written."),
      reply_tools(write_memo(e, MEMO_V2)),
      reply_text("SUMMARY-TWO: memo extended with the bearing capacity check."),
  )
  gap = "1. The memo lacks the bearing capacity check."
  m.script("verifier", reply_text(gap), reply_text("PASS"))
  final = run_async(serve.solve(s))

  workers = m.of("worker")
  assert len(workers) == 4
  feedback = workers[2].last_user
  assert "An independent checking engineer found" in feedback and gap in feedback
  assert "automatic file check" not in feedback
  assert len(m.starts("verifier")) == 2 and len(m.of("verifier")) == 2
  assert "SUMMARY-ONE" in m.starts("verifier")[0].first_user
  assert "SUMMARY-TWO" in m.starts("verifier")[1].first_user
  assert s.text(e.memo) == MEMO_V2
  assert "SUMMARY-TWO" in final and "SUMMARY-ONE" not in final
  assert s.execs == []


def test_gaps_stop_after_the_configured_rounds(env):
  e = env(light=True)
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))
  m.script("worker", reply_tools(write_memo(e)), reply_text("SUMMARY-ONE"))
  m.defaults["verifier"] = reply_text("1. Still wrong.")  # never passes
  m.defaults["worker"] = reply_text("SUMMARY-AGAIN: kept my work.")
  final = run_async(serve.solve(s))

  assert len(m.starts("verifier")) == serve.VERIFY_ROUNDS == 2
  assert len(m.of("worker")) == 2 + serve.VERIFY_ROUNDS  # first run, then one fix per round
  assert "SUMMARY-AGAIN" in final and s.exists(e.memo)


def test_planner_failure_does_not_stop_the_run(env):
  e = env(light=True)
  m, s = e.model, e.session
  m.defaults["planner"] = reply_error(400, "planner is switched off in this test")
  m.script("worker", reply_tools(write_memo(e)), reply_text("SUMMARY: done without a plan."))
  final = run_async(serve.solve(s))

  assert len(m.of("planner")) == 1  # a 400 is not retried
  assert any("planning failed" in line for line in s.logs), s.logs
  worker = m.of("worker")[0]
  assert "## Plan" not in worker.first_user
  assert f"- {e.memo}" in worker.first_user  # the path comes from the task text
  assert "## Plan and checklist" not in m.of("verifier")[0].first_user
  assert s.text(e.memo) == MEMO
  assert final == "SUMMARY: done without a plan."


def test_read_only_roles_cannot_write(env):
  e = env(light=True)
  m, s = e.model, e.session
  stray = f"{s.workdir}/planner_was_here.txt"
  m.script(
      "planner",
      reply_tools(tool_call("write_file", path=stray, content="planner write")),
      plan_reply(e.memo),
  )
  m.script("worker", reply_tools(write_memo(e)), reply_text("SUMMARY: memo written."))
  m.script(
      "verifier",
      reply_tools(
          tool_call("write_file", path=e.memo, content="TAMPERED BY VERIFIER"),
          tool_call("edit_file", path=e.memo, old_text="18 mm", new_text="99 mm"),
      ),
      reply_text("PASS"),
  )
  final = run_async(serve.solve(s))

  planner_calls = m.of("planner")
  assert len(planner_calls) == 2
  assert "not available" in planner_calls[1].tool_results[0]
  assert "## Inventory" not in planner_calls[0].first_user  # PLE_INVENTORY=0 is honoured
  assert not s.exists(stray)

  verifier_calls = m.of("verifier")
  assert len(verifier_calls) == 2 and len(m.starts("verifier")) == 1
  refusals = verifier_calls[1].tool_results
  assert len(refusals) == 2 and all("not available" in r for r in refusals), refusals
  assert s.text(e.memo) == MEMO  # unchanged
  assert final == "SUMMARY: memo written."


def test_single_mode_agent(env):
  e = env()
  m, s = e.model, e.session
  m.script("worker", reply_tools(write_memo(e)), reply_text("SUMMARY: single-agent run."))
  answer = run_async(core.Agent(s).run())

  assert answer == "SUMMARY: single-agent run." == s.final_message
  assert s.text(e.memo) == MEMO
  assert len(m.calls) == 2 and {c.role for c in m.calls} == {"worker"}
  first = m.calls[0]
  assert first.tool_names == BUILT_IN_TOOLS
  assert first.first_user == TASK
  assert s.workdir in message_text(first.messages[0])  # the system prompt names the workdir
  assert first.body["stream"] is True and first.body["stream_options"] == {"include_usage": True}
  assert s.execs == []  # no inventory or check commands in single mode


def test_serve_solve_in_single_mode(env, monkeypatch):
  e = env()
  monkeypatch.setattr(serve, "MODE", "single")
  e.model.script("worker", reply_tools(write_memo(e)), reply_text("SUMMARY: via serve.solve."))
  assert run_async(serve.solve(e.session)) == "SUMMARY: via serve.solve."
  assert {c.role for c in e.model.calls} == {"worker"} and e.session.exists(e.memo)


def test_transient_errors_are_retried(env, monkeypatch):
  e = env()
  monkeypatch.setattr(core, "RETRY_WAITS", (0.05, 0.05, 0.05))
  m, s = e.model, e.session
  m.script(
      "worker",
      reply_error(500, "upstream hiccup"),
      reply_error(429, "slow down"),
      reply_tools(write_memo(e)),
      reply_text("SUMMARY: after retries."),
  )
  assert run_async(core.Agent(s).run()) == "SUMMARY: after retries."
  assert len(m.of("worker")) == 4
  assert sum("model call failed" in line for line in s.logs) == 2
  assert s.text(e.memo) == MEMO


def test_verify_round_runs_after_the_worker_used_its_time_share(env):
  e = env(light=True)  # budget 3600 s; the clock is moved, so the test stays fast
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))

  def jump_clock(body):
    # the worker has worked until 30 % of the task time is left (1080 s): 1000 s left
    s.deadline -= s.time_left() - 1000
    return reply_tools(tool_call("bash", command="echo still working"))

  m.script(
      "worker",
      reply_tools(write_memo(e)),
      jump_clock,
      reply_text("SUMMARY-AT-THE-TIME-SHARE: memo written."),
  )
  final = run_async(serve.solve(s))

  last = m.of("worker")[-1]
  assert last.body["tool_choice"] == "none"  # the worker was wrapped up by its time share
  assert final.startswith("SUMMARY-AT-THE-TIME-SHARE")
  # 1000 s are left, 180 s of them for the final summary: a verify round fits (MIN_ROUND_SEC 600)
  assert len(m.starts("verifier")) == 1


def test_deadline_still_returns_a_final_message(env):
  # 8 s in all: the worker wraps up when 30 % of it is left, and no verify round fits
  e = env(light=True, budget=8)
  m, s = e.model, e.session

  def worker(body):
    last = body["messages"][-1]
    if last["role"] == "user" and "Stop working now" in message_text(last):
      return reply_text("SUMMARY-AT-DEADLINE: partial work only.")
    return reply_tools(tool_call("bash", command="sleep 0.5; echo tick"))

  m.defaults["worker"] = worker
  started = time.monotonic()
  final = run_async(serve.solve(s), timeout=60)
  elapsed = time.monotonic() - started

  assert final == "SUMMARY-AT-DEADLINE: partial work only." == s.final_message
  assert elapsed < 20, elapsed
  assert m.of("worker")[-1].body["tool_choice"] == "none"  # the wrap-up call has no tools
  assert len(m.of("worker")) >= 3
  assert m.of("worker")[1].tool_results[0].startswith("exit code 0")
  assert "minutes left]" in m.of("worker")[1].tool_results[0]
  assert m.of("verifier") == []  # no time for a verify round
