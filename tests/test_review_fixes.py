"""Tests for the fixes from the pre-push review: verdict parsing, deliverable
paths, and what a fix round may put in the final message."""

import serve
from fakes import reply_error, reply_text, reply_tools, run_async, tool_call
from test_e2e import MEMO, MEMO_V2, env, plan_reply, write_memo  # noqa: F401


def test_passed_accepts_pass_with_trailing_words():
  assert serve._passed("PASS")
  assert serve._passed("**PASS**")
  assert serve._passed("PASS - all deliverables verified.")
  assert serve._passed("PASS.\nNo problems found.")
  assert serve._passed("")


def test_passed_rejects_problem_lists():
  assert not serve._passed("1. The memo lacks the bearing check.")
  assert not serve._passed("PASS except:\n1. units missing in table 2")
  assert not serve._passed("PASS with notes:\n- IFC units collapsed 1000x")
  assert not serve._passed("PASSWORD")
  assert not serve._passed("The memo is mostly fine but lacks units.")


class _Session:
  instruction = "x"
  workdir = "/app"
  mcp_servers = []

  def time_left(self):
    return None


def test_normalize_paths():
  run = serve.Run(_Session())
  assert run.normalize(
      ["out/a.md", "/app/out/../out/a.md", "~/b.md", "*.md", "", None, 3]
  ) == ["/app/out/a.md", "~/b.md"]
  assert len(run.normalize([f"f{i}.md" for i in range(150)])) == 100


def test_plan_paths_replace_task_paths():
  run = serve.Run(_Session())
  run.task_paths = ["/app/docs/geotech_report_rev2.pdf", "/app/out/memo.md"]
  assert run.paths == run.task_paths
  run.plan_paths = ["/app/out/memo.md"]
  assert run.paths == ["/app/out/memo.md"]
  prompt = run.worker_prompt()
  assert "geotech_report_rev2.pdf" not in prompt


def test_task_paths_fallback_is_labelled_as_possibly_inputs():
  run = serve.Run(_Session())
  run.task_paths = ["/app/out/memo.md"]
  assert "leave any that are inputs unchanged" in run.worker_prompt()


def test_fix_round_chatter_does_not_replace_the_summary(env):
  e = env(light=True)
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))
  m.script(
      "worker",
      reply_tools(write_memo(e)),
      reply_text("SUMMARY-ONE: memo written, settlement 18 mm."),
      # the fix round: text along with a tool call, then a failing endpoint
      reply_tools(write_memo(e, MEMO_V2), text="Let me fix the memo."),
  )
  m.defaults["worker"] = reply_error(400, "invalid request")
  m.script("verifier", reply_text("1. The memo lacks the bearing check."))
  m.defaults["verifier"] = reply_text("PASS")
  final = run_async(serve.solve(s))

  assert s.text(e.memo) == MEMO_V2
  assert "SUMMARY-ONE" in final
  assert "Let me fix" not in final
  # what taskbridge would send if the task were cancelled mid-fix
  assert "Let me fix" not in s.final_message
  assert any("fix round failed" in line for line in s.logs), s.logs


def test_fix_round_asks_for_a_complete_summary(env):
  e = env(light=True)
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo))
  m.script(
      "worker",
      reply_tools(write_memo(e)),
      reply_text("SUMMARY-ONE"),
      reply_text("SUMMARY-TWO complete"),
  )
  m.script("verifier", reply_text("1. Units missing."), reply_text("PASS"))
  final = run_async(serve.solve(s))

  feedback = m.of("worker")[2].last_user
  assert "complete final summary" in feedback
  assert "do not mention this review" in feedback
  assert final.startswith("SUMMARY-TWO complete")


def test_token_budget_stops_the_run_early(env, monkeypatch):
  import core

  # every fake call reports some tokens, so a budget of 1 is used up by the
  # planner's first call
  monkeypatch.setattr(core, "TOKEN_BUDGET", 1)
  e = env(light=True)
  m, s = e.model, e.session
  m.script("planner", plan_reply(e.memo), reply_text("plan as it stands"))
  # the worker would loop on tool calls forever without the budget
  m.defaults["worker"] = reply_tools(write_memo(e))
  m.script("worker", reply_text("SUMMARY-BUDGET: stopped at the budget."))
  final = run_async(serve.solve(s))

  assert len(m.of("planner")) <= 2
  assert len(m.of("worker")) == 1  # only the wrap-up summary call
  assert m.of("verifier") == []
  assert "SUMMARY-BUDGET" in final
  assert any("token budget used up" in line for line in s.logs), s.logs


def test_no_budget_means_no_limit():
  import core

  class S:
    ple_tokens = 10**9

  assert core.TOKEN_BUDGET == 0
  assert not core.over_budget(S())


def test_planner_wrap_up_asks_for_the_json_block():
  assert "```json" in serve.PLANNER_WRAP_UP
  assert "PASS" in serve.VERIFIER_WRAP_UP


def test_read_file_line_range_and_image_hint(env):
  import core

  e = env(light=True)
  s = e.session
  s.put("inputs/long.py", "".join(f"line_{i}\n" for i in range(1, 21)))
  s.put("inputs/plan.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
  agent = core.Agent(s)
  sl = run_async(agent.read_file("inputs/long.py", start_line=5, end_line=8))
  assert "[lines 5-8 of 20]" in sl and "line_5\n" in sl and "line_8\n" in sl
  assert "line_4\n" not in sl and "line_9\n" not in sl
  hint = run_async(agent.read_file("inputs/plan.png"))
  assert "view_image" in hint and "image/png" in hint


def test_view_image_attaches_user_multimodal_and_degrades_on_400(env):
  import core

  e = env(light=True)
  m, s = e.model, e.session
  s.put("inputs/plan.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
  m.script(
      "worker",
      reply_tools(tool_call("view_image", path="inputs/plan.png")),
      reply_error(400, "model does not support image_url"),
      reply_text("SUMMARY: degraded cleanly."),
  )
  ans = run_async(core.Agent(s).run())
  assert ans == "SUMMARY: degraded cleanly."
  calls = m.of("worker")
  assert len(calls) == 3
  # Call 1 (second request) had the image_url attached as a user message
  img_msg = calls[1].body["messages"][-1]
  assert img_msg["role"] == "user" and isinstance(img_msg["content"], list)
  assert any(p.get("type") == "image_url" for p in img_msg["content"])
  # Call 2 (retry after 400) stripped the image_url cleanly
  retry_msg = calls[2].body["messages"][-1]
  assert not any(
      isinstance(p, dict) and p.get("type") == "image_url"
      for p in (retry_msg.get("content") if isinstance(retry_msg.get("content"), list) else [])
  )


def test_response_input_and_marked_handle_multimodal_list(monkeypatch):
  import core

  msgs = [
      {"role": "system", "content": "sys"},
      {
          "role": "user",
          "content": [
              {"type": "text", "text": "look"},
              {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
          ],
      },
  ]
  ri = core.response_input(msgs)
  assert ri[1]["content"][0] == {"type": "input_text", "text": "look"}
  assert ri[1]["content"][1] == {"type": "input_image", "image_url": "data:image/png;base64,AAA"}
  monkeypatch.setattr(core, "CACHE_MARK", True)
  mk = core.marked(msgs)
  assert mk[1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
