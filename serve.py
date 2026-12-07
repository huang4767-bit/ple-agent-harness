# Copyright 2026 The ple-harness authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Inventory, plan, work, check and verify: a harness for PLE tasks.

Each task runs in five steps:

1. Inventory (no model call): one command lists the task's files, flags
   documents that look like revisions of one another, and reports which tools
   and Python modules the container has.
2. Plan: a read-only agent reads the files and writes the plan, ending with a
   JSON list of every deliverable (path, format, contents) and every hard
   constraint.
3. Work: the worker agent, given the inventory, the plan and the checklist,
   produces the deliverables.
4. Check (no model call): every deliverable path from the task and the plan is
   tested in the container: it exists, is not empty, is a valid file of its
   format, and changed since the task started.
5. Verify: a fresh read-only agent opens each deliverable, recomputes key
   numbers and checks each hard constraint. The check's and the verifier's
   findings go back to the worker for up to `PLE_VERIFY_ROUNDS` rounds.

The final message lists each deliverable with its path. Settings under `env:`
in `submission.yaml` turn steps off for ablations: `PLE_MODE=single` runs the
plain agent, `PLE_INVENTORY=0`, `PLE_PLAN=0`, `PLE_VERIFY_ROUNDS=0` and
`PLE_CHECK=0` drop one step each.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from typing import Any

import checks
import core
import inventory
import taskbridge


def _flag(name: str, default: str) -> bool:
  value = os.environ.get(name, default).strip().lower()
  return value not in ("0", "false", "no", "off", "")


MODE = os.environ.get("PLE_MODE", "full").strip().lower()
USE_INVENTORY = _flag("PLE_INVENTORY", "1")
USE_PLAN = _flag("PLE_PLAN", "1")
USE_CHECK = _flag("PLE_CHECK", "1")
VERIFY_ROUNDS = int(os.environ.get("PLE_VERIFY_ROUNDS", "2"))
# the planner wraps up once it has used this share of the task's time
PLAN_SHARE = float(os.environ.get("PLE_PLAN_SHARE", "0.1"))
# the worker wraps up when this share of the task's time is left, which is kept
# for checking and fixing
CHECK_SHARE = float(os.environ.get("PLE_CHECK_SHARE", "0.3"))
# a verify-and-fix round starts only with at least this long left before the
# final summary
MIN_ROUND_SEC = 600
# With PLE_TOKEN_BUDGET set (core.TOKEN_BUDGET), the shares of it at which the
# planner and the worker wrap up, below which a verifier still starts, and at
# which a verifier wraps up; fixes may use all of it.
PLAN_BUDGET_SHARE = 0.15
WORK_BUDGET_SHARE = 0.8
VERIFY_BUDGET_SHARE = 0.85
VERIFY_STOP_SHARE = 0.95
INVENTORY_CHARS = 12_000
COMMAND_SEC = 90

PLANNER = """You plan an engineering task that another engineer will carry out in a Linux container with no internet \
access. Your tools act inside the container (bash starts in {workdir}); use them to read the task's files (use \
view_image directly on PNG/JPEG drawings, plans, sections, or rendered PDF pages instead of ASCII-art scripts, and \
crop zoomed regions to /tmp + view_image for fine labels), but do not create, change or delete any file of the task \
(scratch files go under /tmp).{mcp}

Work out, from the task and its files:
- every deliverable: its exact path and file name, its format, and everything it must contain;
- which documents govern. Projects carry superseded revisions, drafts and distractors; decide which version applies \
and say why (revision letters, dates, issue status, transmittals, later instructions);
- the hard constraints: every safety, code-compliance and feasibility limit the design must meet, with the clause or \
table it comes from and the numeric limit;
- the method: data to use, formulas or standard procedures, tools in the container that fit (see the inventory);
- how to check each deliverable before handing it over.

You have about {minutes} minutes. Reply with the plan in Markdown. End your reply with one fenced ```json block of \
this shape (paths absolute):
{{"deliverables": [{{"path": "/app/...", "format": "xlsx", "contents": "what it must contain"}}],
  "hard_constraints": ["constraint, limit and source"],
  "governing_documents": ["file and why it governs"]}}"""

WORKER = """You are an expert engineer working on a task in a Linux container. Your tools act inside it: bash (it \
starts in {workdir}), read_file (supports start_line/end_line for large files), view_image, write_file and edit_file. \
The container has no internet access.{mcp}

How to work:
- Read the whole task, then the plan and checklist you are given. Follow the plan, and correct it where the files \
show it is wrong.
- When inputs include images or drawings (.png, .jpg, rendered PDF pages), inspect them directly with view_image \
(and crop zoomed regions to /tmp with python3 + view_image when reading fine dimensions, callouts, or coordinates) \
instead of writing ASCII-art or ad-hoc OCR scripts.
- Use the governing revision of each document; superseded drafts and distractor files are common.
- Compute every number with code (python3), not by hand, and carry units through. Quote the clause, table or page \
you take each limit or coefficient from.
- Meet every hard constraint (safety, code compliance, feasibility): one violated hard constraint loses most of the \
credit for that deliverable. Check each one explicitly and state the margin.
- Write each deliverable exactly at the path, under the name and in the format the task asks for. Write a first \
complete version early, then improve it.
- Produce office and binary formats (docx, xlsx, pdf, dxf, ifc, ...) with code and the libraries in the container, so \
they are real files of that format. Never leave placeholders (TODO, TBD).
- Before you finish, open every deliverable again and verify the actual generated output, not just in-memory arrays: \
if a deliverable is a generator script (e.g. a .py that builds an .ifc, .dxf, .pdf or .xlsx), run it headless into \
/tmp and re-read the produced file independently. For IFC/3D models, always run ifcopenshell.validate(..., \
express_rules=True), compute real world-space SI bounding boxes via ifcopenshell.geom.create_shape with \
use-world-coords=True (note: raw IfcCartesianPoint uses project units, whereas ifcopenshell.api placement matrices \
take metres and convert), and run independent 3D clash detection with ifcopenshell.geom.tree populated using LOCAL \
geometry (default geom.settings(), WITHOUT use-world-coords=True, because the tree applies placements itself) \
checking BOTH clash_intersection_many(tolerance=0.002) AND clash_collision_many(allow_touching=False). Leave an \
explicit small clearance gap (e.g. 5-20 mm, well within any joint tolerance) at segment joints and between equipment \
and walls so zero-gap touching faces do not trigger collision failures.
- You have about {minutes} minutes for this step; the time left is shown after the results of your tools.

When the work is done, answer without calling a tool: a concise summary of each deliverable (its path), the key \
results with units, the governing documents you used, and each hard constraint with its margin. That answer is graded \
together with your files."""

VERIFIER = """You are an independent checking engineer. Another engineer did a task in a Linux container; your tools \
act inside it (bash starts in {workdir}; read_file supports start_line/end_line; view_image inspects drawings/images). \
Do not create, change or delete any file of the task (scratch files go under /tmp), and do not use tools that \
send, create or modify anything.{mcp}

You get the task, the plan with its checklist, the engineer's summary, and an automatic file check. Then:
- Open every deliverable (read long files in full using start_line/end_line): is it at the exact path, in the format \
asked, complete, without placeholders?
- If a deliverable is a generator script (.py producing .ifc/.dxf/.pdf/.xlsx), execute it headless into /tmp and \
inspect the actual generated output file rather than trusting script stdout or in-memory self-checks.
- For IFC/CAD/3D models, re-open the saved IFC with ifcopenshell, run validate(..., express_rules=True), check real \
SI world-space bounding boxes via ifcopenshell.geom.create_shape (use-world-coords=True, catching any 1000x unit or \
placement-scale mismatch), and run independent 3D clash checks via ifcopenshell.geom.tree populated with LOCAL \
geometry (default geom.settings(), NOT use-world-coords=True) running BOTH clash_intersection_many(tolerance=0.002) \
AND clash_collision_many(allow_touching=False) so zero-gap touching overlaps are caught too.
- Check each item the task asks for, one by one, cross-checking drawings directly with view_image where applicable.
- Recompute the key numbers yourself with python3 from the source files, and compare.
- Check every hard constraint (safety, code compliance, feasibility) against its limit and source clause.
- Check that the governing revision of each input was used.

You have about {minutes} minutes. If everything holds, reply with the single word PASS. Otherwise reply with a \
numbered list of the problems, most serious first, each specific enough to fix (file, what is wrong, what it should \
be). Do not list style preferences."""


def _json_block(text: str) -> dict[str, Any]:
  """Returns the last fenced JSON object in `text`, or an empty dict."""
  for block in reversed(re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)):
    try:
      data = json.loads(block)
    except ValueError:
      continue
    if isinstance(data, dict):
      return data
  return {}


def _passed(verdict: str) -> bool:
  """Whether a verifier reply names no problems.

  "PASS", "PASS - all verified." and an empty reply pass; a reply that does not
  start with PASS, or that lists numbered/bulleted problems, does not.
  """
  if not verdict.strip():
    return True
  if not re.match(r"\W*PASS\b", verdict, re.I):
    return False
  return not re.search(r"^\s*(?:\d+[.)]|[-*\u2022])\s", verdict, re.M)


PLANNER_WRAP_UP = (
    "Stop reading files now and reply with the plan as it stands, ending with"
    " the ```json block described in your instructions."
)
VERIFIER_WRAP_UP = (
    "Stop checking now and reply: PASS, or the numbered list of the problems"
    " you have found so far."
)
FIX_PROMPT = (
    "\n\nFix the findings that are right, and leave your work as it is where a"
    " finding is wrong. After editing any generator script, re-run it so its"
    " generated output file is updated on disk, then open the deliverables"
    " again. Finally reply with the complete final summary, self-contained,"
    " replacing your previous one (each deliverable with its path, key results"
    " with units, governing documents, hard constraints with margins); do not"
    " mention this review."
)
# the fix in the last round wraps up this long before the deadline, so its
# final summary has time to finish
LAST_SUMMARY_SEC = 600


class Run:
  """One task: the steps of the module docstring, and their shared state."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.task = session.instruction
    self.workdir = session.workdir or "/app"
    self.total = session.time_left()
    self.inventory = ""
    self.plan = ""
    self.checklist: dict[str, Any] = {}
    # paths the task text names in an output context (inputs can slip in)
    self.task_paths: list[str] = []
    # paths of the plan's deliverables (preferred when there are any)
    self.plan_paths: list[str] = []
    self.baseline: list[dict[str, Any]] = []
    self.results: list[dict[str, Any]] = []

  @property
  def paths(self) -> list[str]:
    """The deliverable paths to check: the plan's, else the task text's."""
    return self.plan_paths or self.task_paths

  def until(self, share: float) -> float:
    """Seconds left on the task clock when `share` of the total time is left."""
    return 0 if self.total is None else self.total * share

  def left(self) -> float | None:
    return self.session.time_left()

  async def command(self, command: str) -> str:
    """Runs a harness command (not the model's) in the task container."""
    left = self.left()
    timeout = (
        COMMAND_SEC if left is None else max(1, min(COMMAND_SEC, int(left / 10)))
    )
    try:
      result = await self.session.exec(command, timeout)
    except taskbridge.TaskError as exc:
      await self.session.log(f"harness command failed: {exc}")
      return ""
    return result.get("output") or ""

  async def take_inventory(self) -> None:
    data = inventory.parse_inventory_output(
        await self.command(inventory.build_inventory_command(self.workdir))
    )
    if data:
      self.inventory = inventory.format_inventory(data, INVENTORY_CHARS)
    await self.session.log(f"inventory: {len(self.inventory)} characters")

  def normalize(self, paths: list[Any]) -> list[str]:
    """Absolute, normalized, unique paths, at most 100 of them.

    The check's one-line JSON result must stay under the protocol's 100 KB
    output cap. Paths under `~` are left for the container to expand.
    """
    out: list[str] = []
    for path in paths:
      if not isinstance(path, str) or not path.strip():
        continue
      path = path.strip()
      if not path.startswith(("/", "~")):
        path = posixpath.join(self.workdir, path)
      if not path.startswith("~"):
        path = posixpath.normpath(path)
      if path not in out and "*" not in path and len(out) < 100:
        out.append(path)
    return out

  async def check(self) -> list[dict[str, Any]]:
    if not self.paths:
      return []
    return checks.parse_check_output(
        await self.command(checks.build_check_command(self.paths))
    )

  def context(self) -> str:
    """The inventory section of a first message."""
    if not self.inventory:
      return ""
    return (
        "\n\n## Inventory of the task's files (taken at the start)\n"
        f"{self.inventory}"
    )

  async def make_plan(self) -> core.Agent:
    planner = core.Agent(
        self.session,
        PLANNER,
        ("bash", "read_file", "view_image"),
        final=False,
        name="planner",
        wrap_up=PLANNER_WRAP_UP,
    )
    planner.budget_share = PLAN_BUDGET_SHARE
    self.plan = await planner.run(
        f"## Task\n{self.task}{self.context()}", self.until(1 - PLAN_SHARE)
    )
    self.checklist = _json_block(self.plan)
    self.plan_paths = self.normalize([
        d.get("path", "")
        for d in self.checklist.get("deliverables") or []
        if isinstance(d, dict)
    ])
    await self.session.log(
        f"plan: {len(self.plan)} characters,"
        f" {len(self.plan_paths)} deliverable paths"
    )
    return planner

  def worker_prompt(self) -> str:
    parts = [self.task, self.context()]
    if self.plan:
      parts.append(
          "\n\n## Plan (from a planning engineer who read the files)\n"
          f"{self.plan}"
      )
    if self.plan_paths:
      parts.append(
          "\n\n## Deliverable paths (checked automatically before you finish)\n"
          + "\n".join(f"- {p}" for p in self.plan_paths)
      )
    elif self.task_paths:
      parts.append(
          "\n\n## Paths the task names that look like outputs (checked"
          " automatically; leave any that are inputs unchanged)\n"
          + "\n".join(f"- {p}" for p in self.task_paths)
      )
    return "".join(parts)

  async def verify(
      self, worker: core.Agent, summary: str, problems: str, until: float
  ) -> str:
    verifier = core.Agent(
        self.session,
        VERIFIER,
        ("bash", "read_file", "view_image"),
        final=False,
        mcp_from=worker,
        name="verifier",
        wrap_up=VERIFIER_WRAP_UP,
    )
    verifier.budget_share = VERIFY_STOP_SHARE
    review = [f"## Task\n{self.task}"]
    if self.plan:
      review.append(f"## Plan and checklist\n{self.plan}")
    review.append(f"## The engineer's summary\n{summary or '(none)'}")
    review.append(
        "## Automatic file check\n"
        + (
            checks.deliverable_summary(self.results)
            or "(no deliverable paths known)"
        )
        + (f"\nProblems found:\n{problems}" if problems else "")
    )
    return await verifier.run("\n\n".join(review), until)

  async def solve(self) -> str:
    session = self.session
    if USE_INVENTORY:
      try:
        await self.take_inventory()
      except taskbridge.Cancelled:
        raise
      except Exception as exc:  # pylint: disable=broad-except
        await session.log(f"inventory failed: {exc!r}")
    self.task_paths = self.normalize(
        checks.likely_outputs(
            self.task,
            checks.extract_paths(self.task, self.workdir),
            self.workdir,
        )
    )
    planner = None
    if USE_PLAN:
      try:
        planner = await self.make_plan()
      except taskbridge.Cancelled:
        raise
      except Exception as exc:  # pylint: disable=broad-except
        await session.log(f"planning failed, working without a plan: {exc!r}")
    if USE_CHECK and self.paths:
      # after planning, so the plan's paths are included; the planner changes
      # no files
      self.baseline = await self.check()
    worker = core.Agent(
        session, WORKER, final=True, mcp_from=planner, name="worker"
    )
    worker.budget_share = WORK_BUDGET_SHARE
    summary = await worker.run(self.worker_prompt(), self.until(CHECK_SHARE))
    # fixes may use the rest of the token budget
    worker.budget_share = 1.0
    # with verification off, the file check still gets one round
    rounds = max(VERIFY_ROUNDS, 1 if USE_CHECK else 0)
    for n in range(rounds):
      left = self.left()
      if left is not None and left - core.FINISH_MARGIN_SEC < MIN_ROUND_SEC:
        break
      if core.over_budget(session):
        await session.log("token budget used up: no more check rounds")
        break
      last = n == rounds - 1
      problems = ""
      if USE_CHECK:
        self.results = await self.check()
        # "unchanged since the start" means something only for paths the plan
        # names as deliverables; the task text also names inputs
        problems = checks.describe_problems(
            self.results, self.baseline if self.plan_paths else None
        )
      # a missing or broken file goes back to the worker before a verifier
      # spends a model call on it, except in the last round
      broken = any(not r.get("ok") for r in self.results)
      verdict = ""
      # the round's time: what is left, split over the rounds still to come;
      # the verifier gets 40% of it and the fix the rest
      per = (left - core.FINISH_MARGIN_SEC) / (rounds - n) if left else 0
      fix_until = 0.0
      if left:
        fix_until = left - per
        if last:
          fix_until = max(fix_until, min(LAST_SUMMARY_SEC, left / 4))
      verify_budget = not core.over_budget(session, VERIFY_BUDGET_SHARE)
      if n < VERIFY_ROUNDS and (not broken or last) and verify_budget:
        try:
          verdict = await self.verify(
              worker, summary, problems, (left - 0.4 * per) if left else 0
          )
        except taskbridge.Cancelled:
          raise
        except Exception as exc:  # pylint: disable=broad-except
          await session.log(f"verification failed: {exc!r}")
        await session.log(f"verifier: {verdict[:1000]}")
      gaps = []
      if problems:
        gaps.append(f"The automatic file check found:\n{problems}")
      if verdict and not _passed(verdict):
        gaps.append(f"An independent checking engineer found:\n{verdict}")
      if not gaps:
        break
      # worker.answer is the last complete answer; while it is set, text said
      # along with tool calls in the fix round stays out of the final message
      worker.answer = worker.answer or summary
      before = worker.answer
      try:
        await worker.follow_up("\n\n".join(gaps) + FIX_PROMPT, fix_until)
      except taskbridge.Cancelled:
        raise
      except Exception as exc:  # pylint: disable=broad-except
        await session.log(f"fix round failed: {exc!r}")
      # only a new complete answer replaces the summary
      if worker.answer and worker.answer != before:
        summary = worker.answer
      session.final_message = summary or session.final_message
    if USE_CHECK and self.paths:
      self.results = await self.check()
      # If the final fix round left a deterministic file/format/IFC clash
      # failure and time/budget remain, give the worker one fast repair pass.
      problems = checks.describe_problems(
          self.results, self.baseline if self.plan_paths else None
      )
      broken = any(not r.get("ok") for r in self.results)
      left = self.left()
      if (
          broken
          and problems
          and not core.over_budget(session)
          and (left is None or left - core.FINISH_MARGIN_SEC >= MIN_ROUND_SEC)
      ):
        worker.answer = worker.answer or summary
        before = worker.answer
        fix_until = (
            min(LAST_SUMMARY_SEC, left / 4) if left else 0.0
        )
        try:
          await worker.follow_up(
              f"The automatic file check found:\n{problems}" + FIX_PROMPT,
              fix_until,
          )
        except taskbridge.Cancelled:
          raise
        except Exception as exc:  # pylint: disable=broad-except
          await session.log(f"final check repair failed: {exc!r}")
        if worker.answer and worker.answer != before:
          summary = worker.answer
        session.final_message = summary or session.final_message
        self.results = await self.check()
    return self.final_message(summary or session.final_message)

  def final_message(self, summary: str) -> str:
    listing = checks.deliverable_summary(self.results)
    if listing and listing not in summary:
      summary = f"{summary}\n\nDeliverables:\n{listing}".strip()
    return summary


async def solve(session: taskbridge.Session) -> str:
  """Solves one task (see the module docstring)."""
  print(
      f"task: workdir {session.workdir}, model {core.MODEL}, mode {MODE},"
      f" {len(session.mcp_servers)} MCP server(s)",
      file=sys.stderr,
  )
  if MODE == "single":
    return await core.Agent(session).run()
  return await Run(session).solve()


if __name__ == "__main__":
  taskbridge.run(solve)
