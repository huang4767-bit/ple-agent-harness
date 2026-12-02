"""Test doubles for the offline end-to-end tests: a fake task container and a fake model.

FakeSession  stands in for taskbridge.Session. The "container" is a real local
             directory; commands run through MinGit's sh.exe (no bash on PATH).
FakeModel    is an OpenAI-compatible /v1/chat/completions endpoint (SSE streaming)
             that answers from per-role scripts.

How the Windows host plays the Linux container (the "path trick")
-----------------------------------------------------------------
The task's workdir is a posix path such as ``/ple_e2e_ab12cd34``. Three programs
see that path, and each resolves it differently:

* Python (read_file/write_file here, and ``python3`` inside a command): a leading
  ``/`` means "root of the current drive", so it is ``C:\\ple_e2e_ab12cd34``.
* MSYS tools (``ls``, ``cat``, ``find``, the shell's own redirections): ``/`` is
  the MinGit install root, so the same path would be
  ``<mingit>\\ple_e2e_ab12cd34``. To make both agree, the real directory is created
  there and ``C:\\ple_e2e_ab12cd34`` is a directory junction to it (so MSYS ``find``
  sees a real directory, and Python reaches it through the junction). Both are
  removed in cleanup; stale ones from crashed runs are swept at the start. If
  ``mklink /J`` fails, the real directory is plain ``C:\\ple_e2e_ab12cd34`` and
  MSYS tools only work with relative paths (``session.linked`` is False).
* ``python3``: MinGit has none, so a shim dir holds extensionless ``python3`` and
  ``python`` sh scripts that exec the base interpreter of the venv (the venv's own
  python.exe starts the container scripts 5x slower), plus ``sleep``, ``which`` and
  ``bash`` shims. The environment sets MSYS_NO_PATHCONV=1 and MSYS2_ARG_CONV_EXCL=*
  so that arguments such as ``/ple_e2e_x/a.md`` reach python unchanged.
* MinGit's ``sh -c`` cuts a command at 8191 characters, so longer commands run from
  a script file. Every harness command that starts ``python3 -c 'import
  base64;exec(base64.b64decode(...))'`` costs about 1 s on this machine.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import taskbridge

MINGIT = Path(os.environ.get("PLE_TEST_MINGIT", r"C:\Users\Administrator\tools\mingit"))
MINGIT_BIN = MINGIT / "usr" / "bin"
# On Linux and macOS the container is a temp dir and commands run in /bin/bash.
POSIX = os.name != "nt"
SH = Path("/bin/bash") if POSIX else MINGIT_BIN / "sh.exe"
DRIVE = os.environ.get("SystemDrive", "C:")  # where "/x" lives for Windows programs
PREFIX = "ple_e2e_"
LONG_COMMAND = 6000  # longer commands run from a script file (see FakeSession._run)


def have_sh() -> bool:
  return SH.exists()


# ---------------------------------------------------------------- shim + sweep


def make_shim_dir(parent: str | None = None) -> str:
  """Creates a dir with extensionless `python3` / `python` / `bash` sh scripts."""
  shim = tempfile.mkdtemp(prefix="ple_shim_", dir=parent)
  # The venv's python.exe runs the stdlib-only container scripts (checks, inventory)
  # 5x slower than the interpreter it was made from, so the shims use that one.
  python = (getattr(sys, "_base_executable", None) or sys.executable).replace("\\", "/")
  scripts = {
      "python3": f'#!/bin/sh\nexec "{python}" "$@"\n',
      "python": f'#!/bin/sh\nexec "{python}" "$@"\n',
  }
  if not POSIX:
    scripts.update(_windows_shims(python))
  for name, text in scripts.items():
    with open(os.path.join(shim, name), "wb") as f:  # LF endings: a CR breaks the shebang
      f.write(text.encode())
    if POSIX:
      os.chmod(os.path.join(shim, name), 0o755)
  return shim


def _windows_shims(python: str) -> dict[str, str]:
  return {
      "bash": '#!/bin/sh\nexec /usr/bin/sh "$@"\n',
      # MinGit has no sleep or which
      "sleep": f'#!/bin/sh\nexec "{python}" -c "import sys,time;time.sleep(float(sys.argv[1]))" "$@"\n',
      "which": '#!/bin/sh\nfor c in "$@"; do command -v "$c" || exit 1; done\n',
  }


def sweep_stale(max_age_sec: float = 3600) -> None:
  """Removes C:\\ple_e2e_* dirs and MinGit junctions left by crashed runs."""
  if POSIX:
    return  # temp dirs; nothing at the filesystem root
  now = time.time()
  for base in (Path(DRIVE + os.sep), MINGIT):
    try:
      entries = list(base.glob(PREFIX + "*"))
    except OSError:
      continue
    for entry in entries:
      try:
        if now - entry.lstat().st_mtime < max_age_sec:
          continue
        if os.path.isjunction(entry):
          os.rmdir(entry)  # the junction only
        elif entry.is_dir():
          shutil.rmtree(entry, ignore_errors=True)
      except OSError:
        pass


# ------------------------------------------------------------------ FakeSession


class FakeSession:
  """Mimics taskbridge.Session for one task, backed by a real local directory."""

  def __init__(
      self,
      instruction: str,
      *,
      shim_dir: str,
      budget: float | None = 3600,
      limits: dict[str, Any] | None = None,
      mcp_servers: list[dict[str, Any]] | None = None,
  ):
    if POSIX:
      self.local_root = tempfile.mkdtemp(prefix=PREFIX)
      self.workdir = self.local_root
    else:
      self.workdir = f"/{PREFIX}{secrets.token_hex(4)}"
      self.local_root = f"{DRIVE}{self.workdir}"
    self.instruction = instruction
    self.limits = limits if limits is not None else {
        "agent_timeout_sec": 3600,
        "exec_timeout_sec": 600,
    }
    self.mcp_servers = mcp_servers or []
    self.final_message = ""
    self.cancelled = asyncio.Event()
    self.deadline = None if budget is None else time.monotonic() + budget
    self.shim_dir = shim_dir
    self.logs: list[str] = []
    self.usages: list[tuple[str, int, int, int]] = []
    self.execs: list[str] = []
    self.exec_seconds: list[float] = []
    if POSIX:
      self.linked, self.msys_root = True, None
      return
    # the real directory sits where MSYS tools expect "/ple_e2e_x"; C:\ple_e2e_x
    # (what Python means by "/ple_e2e_x") is a junction to it
    self.msys_root = MINGIT / self.workdir.lstrip("/")
    os.makedirs(self.msys_root, exist_ok=True)
    made = subprocess.run(  # mklink wants backslashes
        ["cmd", "/c", "mklink", "/J", os.path.normpath(self.local_root), str(self.msys_root)],
        capture_output=True,
    )
    self.linked = made.returncode == 0
    if not self.linked:
      shutil.rmtree(self.msys_root, ignore_errors=True)
      os.makedirs(self.local_root, exist_ok=True)

  # -- helpers for the tests (synchronous, outside the harness's view) --------

  def local(self, path: str) -> str:
    """Local Windows path of a container path; refuses paths outside the workdir."""
    path = path if path.startswith("/") else f"{self.workdir}/{path}"
    if path != self.workdir and not path.startswith(self.workdir + "/"):
      raise taskbridge.TaskError(f"{path}: outside the task's directory ({self.workdir})")
    return path if POSIX else DRIVE + path

  def put(self, path: str, content: str | bytes = "") -> str:
    """Seeds a file (parents created); returns its container path."""
    local = self.local(path)
    os.makedirs(os.path.dirname(local), exist_ok=True)
    data = content.encode() if isinstance(content, str) else content
    with open(local, "wb") as f:
      f.write(data)
    return path if path.startswith("/") else f"{self.workdir}/{path}"

  def text(self, path: str) -> str:
    with open(self.local(path), "rb") as f:
      return f.read().decode("utf-8")

  def exists(self, path: str) -> bool:
    return os.path.exists(self.local(path))

  def cleanup(self) -> None:
    if POSIX:
      shutil.rmtree(self.local_root, ignore_errors=True)
    elif self.linked:
      try:
        os.rmdir(self.local_root)  # removes the junction only, not its target
      except OSError:
        pass
      shutil.rmtree(self.msys_root, ignore_errors=True)
    else:
      shutil.rmtree(self.local_root, ignore_errors=True)

  # -- taskbridge.Session API -------------------------------------------------

  def time_left(self) -> float | None:
    return None if self.deadline is None else self.deadline - time.monotonic()

  def _env(self) -> dict[str, str]:
    env = dict(os.environ)
    env["MSYS_NO_PATHCONV"] = "1"
    env["MSYS2_ARG_CONV_EXCL"] = "*"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    dirs = [self.shim_dir] if POSIX else [self.shim_dir, str(MINGIT_BIN)]
    env["PATH"] = os.pathsep.join(dirs + [env.get("PATH", "")])
    return env

  def _run(self, command: str, timeout: float) -> dict[str, Any]:
    script = None
    argv = [str(SH), "-c", command]
    if len(command) > LONG_COMMAND and not POSIX:
      # MinGit's `sh -c` cuts its command at 8191 characters (a Windows command-line
      # limit a Linux bash does not have), so a long command runs from a file
      script = os.path.join(self.shim_dir, f"cmd_{secrets.token_hex(4)}.sh")
      with open(script, "wb") as f:
        f.write(command.encode("utf-8"))
      argv = [str(SH), script.replace("\\", "/")]
    proc = subprocess.Popen(
        argv,
        cwd=self.local_root,
        env=self._env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=POSIX,
    )
    timed_out = False
    try:
      out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
      timed_out = True
      if POSIX:
        try:
          os.killpg(proc.pid, 9)
        except OSError:
          pass
      else:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True
        )
      try:
        out, _ = proc.communicate(timeout=5)
      except subprocess.TimeoutExpired:
        out = b""
    finally:
      if script:
        try:
          os.remove(script)
        except OSError:
          pass
    return {
        "exit_code": -1 if timed_out else proc.returncode,
        "output": (out or b"").decode("utf-8", "replace"),
        "truncated": False,
        "timed_out": timed_out,
    }

  async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
    self.execs.append(command)
    timeout = max(1, min(int(timeout_sec or 120), 600))
    started = time.perf_counter()
    result = await asyncio.to_thread(self._run, command, timeout)
    self.exec_seconds.append(round(time.perf_counter() - started, 2))
    return result

  async def read_file(self, path: str) -> bytes:
    try:
      with open(self.local(path), "rb") as f:
        return f.read()
    except FileNotFoundError:
      raise taskbridge.TaskError(f"{path}: no such file or directory") from None
    except OSError as exc:  # a directory, a permission problem
      raise taskbridge.TaskError(f"{path}: {exc.strerror or exc}") from None

  async def write_file(self, path: str, data: bytes | str, append: bool = False) -> int:
    if not isinstance(data, (bytes, bytearray, str)):
      raise taskbridge.TaskError("write_file: the data is bytes or text")
    local = self.local(path)
    raw = data.encode() if isinstance(data, str) else bytes(data)
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, "ab" if append else "wb") as f:
      f.write(raw)
    return os.path.getsize(local)

  async def http(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
    raise taskbridge.TaskError("http: the fake task has no MCP servers")

  async def log(self, text: str) -> None:
    self.logs.append(text)

  async def usage(
      self,
      model: str,
      input_tokens: int = 0,
      output_tokens: int = 0,
      cache_read_tokens: int = 0,
  ) -> None:
    self.usages.append((model, input_tokens, output_tokens, cache_read_tokens))


# -------------------------------------------------------------------- FakeModel

PLANNER_MARK = "You plan an engineering task"
VERIFIER_MARK = "independent checking engineer"


def system_text(body: dict[str, Any]) -> str:
  messages = body.get("messages") or []
  if not messages:
    return ""
  content = messages[0].get("content")
  if isinstance(content, list):
    return "".join(p.get("text", "") for p in content if isinstance(p, dict))
  return content or ""


def role_of(body: dict[str, Any]) -> str:
  """planner / verifier / worker, from the system prompt."""
  system = system_text(body)
  if PLANNER_MARK in system:
    return "planner"
  if VERIFIER_MARK in system:
    return "verifier"
  return "worker"


def message_text(message: dict[str, Any]) -> str:
  content = message.get("content")
  if isinstance(content, list):
    return "".join(p.get("text", "") for p in content if isinstance(p, dict))
  return content or ""


class Call:
  """One recorded request to the fake model."""

  def __init__(self, index: int, role: str, body: dict[str, Any]):
    self.index = index
    self.role = role
    self.body = body

  @property
  def messages(self) -> list[dict[str, Any]]:
    return self.body.get("messages") or []

  @property
  def tool_names(self) -> list[str]:
    return [t["function"]["name"] for t in self.body.get("tools") or []]

  @property
  def first_user(self) -> str:
    users = [message_text(m) for m in self.messages if m.get("role") == "user"]
    return users[0] if users else ""

  @property
  def user_texts(self) -> list[str]:
    return [message_text(m) for m in self.messages if m.get("role") == "user"]

  @property
  def tool_results(self) -> list[str]:
    return [message_text(m) for m in self.messages if m.get("role") == "tool"]

  @property
  def is_start(self) -> bool:
    """The first request of a conversation: system prompt plus one user message."""
    return len(self.messages) == 2

  @property
  def last_user(self) -> str:
    users = self.user_texts
    return users[-1] if users else ""

  def __repr__(self) -> str:
    return f"<Call #{self.index} {self.role} msgs={len(self.messages)}>"


def tool_call(name: str, **arguments: Any) -> dict[str, Any]:
  """A scripted tool call: tool_call("write_file", path=..., content=...)."""
  return {"name": name, "arguments": arguments}


def reply_text(text: str) -> dict[str, Any]:
  return {"text": text}


def reply_tools(*calls: dict[str, Any], text: str = "") -> dict[str, Any]:
  spec: dict[str, Any] = {"tool_calls": list(calls)}
  if text:
    spec["text"] = text
  return spec


def reply_error(status: int, message: str) -> dict[str, Any]:
  return {"status": status, "error": message}


def _normalise(spec: Any) -> dict[str, Any]:
  if isinstance(spec, str):
    return {"text": spec}
  if isinstance(spec, dict):
    return spec
  raise TypeError(f"a reply spec is a str or a dict, got {type(spec).__name__}")


def _pieces(text: str, parts: int) -> list[str]:
  if len(text) < parts * 2:
    return [text] if text else []
  step = -(-len(text) // parts)
  return [text[i : i + step] for i in range(0, len(text), step)]


def sse_events(spec: dict[str, Any], body: dict[str, Any], rid: str) -> list[dict[str, Any]]:
  """chat.completion.chunk objects for a reply: text, tool calls, finish, usage."""
  base = {
      "id": rid,
      "object": "chat.completion.chunk",
      "created": int(time.time()),
      "model": body.get("model") or "fake-model",
  }

  def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
    return {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

  events = [chunk({"role": "assistant", "content": ""})]
  text = spec.get("text") or ""
  for piece in _pieces(text, 3):
    events.append(chunk({"content": piece}))
  calls = spec.get("tool_calls") or []
  for i, call in enumerate(calls):
    args = call.get("arguments", {})
    args = args if isinstance(args, str) else json.dumps(args)
    events.append(
        chunk({
            "tool_calls": [{
                "index": i,
                "id": call.get("id") or f"call_{rid[-6:]}_{i}",
                "type": "function",
                "function": {"name": call["name"], "arguments": ""},
            }]
        })
    )
    for piece in _pieces(args, 3):
      events.append(chunk({"tool_calls": [{"index": i, "function": {"arguments": piece}}]}))
  finish = spec.get("finish_reason") or ("tool_calls" if calls else "stop")
  events.append(chunk({}, finish))
  prompt = max(1, len(json.dumps(body.get("messages") or [])) // 4)
  completion = max(1, (len(text) + sum(len(json.dumps(c.get("arguments", ""))) for c in calls)) // 4)
  usage = spec.get("usage") or {
      "prompt_tokens": prompt,
      "completion_tokens": completion,
      "total_tokens": prompt + completion,
  }
  events.append({**base, "choices": [], "usage": usage})
  return events


DEFAULT_REPLIES: dict[str, Any] = {
    "planner": {"text": "Plan: do the task. No deliverables identified."},
    "worker": {"text": "Done."},
    "verifier": {"text": "PASS"},
}


class FakeModel:
  """An OpenAI-compatible endpoint with scripted replies.

  Scripts: `model.script("worker", reply1, reply2, ...)` queues replies for a role;
  an entry may also be a callable `f(body) -> spec` evaluated when its turn comes.
  An empty queue falls back to `model.defaults[role]` (a spec or a callable). To
  decide replies in some other way, pass `policy(request_json) -> spec`.

  A reply spec is `{"text": ...}`, `{"tool_calls": [{"name": ..., "arguments": {...}}]}`
  (both together are allowed), or `{"status": 400, "error": "..."}`. Optional keys:
  `finish_reason`, `usage`. Helpers: reply_text, reply_tools, tool_call, reply_error.
  """

  def __init__(self, policy: Callable[[dict[str, Any]], Any] | None = None):
    self.policy = policy or self._scripted
    self.queues: dict[str, deque] = {r: deque() for r in DEFAULT_REPLIES}
    self.defaults: dict[str, Any] = dict(DEFAULT_REPLIES)
    self.calls: list[Call] = []
    self._lock = threading.Lock()
    model = self

    class Handler(BaseHTTPRequestHandler):
      protocol_version = "HTTP/1.0"  # the connection closes after each reply

      def log_message(self, *args: Any) -> None:
        pass

      def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        if not self.path.rstrip("/").endswith("/chat/completions"):
          self._json(404, {"error": {"message": f"no route {self.path}", "type": "not_found"}})
          return
        try:
          body = json.loads(raw)
        except ValueError:
          self._json(400, {"error": {"message": "invalid json", "type": "invalid_request_error"}})
          return
        with model._lock:
          call = Call(len(model.calls), role_of(body), body)
          model.calls.append(call)
          spec = _normalise(model.policy(body))
        if spec.get("status"):
          status = int(spec["status"])
          kind = "invalid_request_error" if status == 400 else "server_error"
          self._json(
              status,
              {"error": {"message": spec.get("error", "error"), "type": kind, "param": None, "code": None}},
          )
          return
        if spec.get("delay"):
          time.sleep(float(spec["delay"]))
        if not body.get("stream"):
          self._json(400, {"error": {"message": "the fake model only streams", "type": "invalid_request_error"}})
          return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        rid = f"chatcmpl-{len(model.calls):06d}"
        for event in sse_events(spec, body, rid):
          self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
          self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

      def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    self.server.daemon_threads = True
    # a short poll interval keeps server.shutdown() from waiting half a second
    self.thread = threading.Thread(
        target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )

  # -- lifecycle ---------------------------------------------------------------

  @property
  def port(self) -> int:
    return self.server.server_address[1]

  @property
  def base_url(self) -> str:
    return f"http://127.0.0.1:{self.port}/v1"

  def start(self) -> "FakeModel":
    self.thread.start()
    return self

  def stop(self) -> None:
    self.server.shutdown()
    self.server.server_close()

  def make_client(self) -> Any:
    import openai

    return openai.AsyncOpenAI(base_url=self.base_url, api_key="x", max_retries=0, timeout=30)

  # -- scripting ---------------------------------------------------------------

  def script(self, role: str, *replies: Any) -> "FakeModel":
    self.queues[role].extend(replies)
    return self

  def _scripted(self, body: dict[str, Any]) -> Any:
    role = role_of(body)
    entry = self.queues[role].popleft() if self.queues[role] else self.defaults[role]
    return entry(body) if callable(entry) else entry

  # -- inspection --------------------------------------------------------------

  def of(self, role: str) -> list[Call]:
    """All requests a role made, in order."""
    return [c for c in self.calls if c.role == role]

  def starts(self, role: str) -> list[Call]:
    """The first request of each conversation of a role."""
    return [c for c in self.of(role) if c.is_start]

  def pending(self, role: str) -> int:
    """Scripted replies not yet used."""
    return len(self.queues[role])


# ---------------------------------------------------------------------- running


def run_async(coro: Any, timeout: float = 90) -> Any:
  """asyncio.run with a hang guard; closes core's client so no sockets leak."""
  import core

  async def main() -> Any:
    try:
      return await asyncio.wait_for(coro, timeout)
    finally:
      await core.client.close()

  return asyncio.run(main())
