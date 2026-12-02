"""Shared setup for the harness tests.

The environment is fixed BEFORE `serve` / `core` are imported, because both read
their settings at import time (MODEL_NAME, PLE_* switches, token limits).
"""

import os
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
for _path in (str(HARNESS), str(Path(__file__).resolve().parent)):
  if _path not in sys.path:
    sys.path.insert(0, _path)

os.environ["MODEL_NAME"] = "fake-model"
os.environ["MODEL_BASE_URL"] = "http://127.0.0.1:9/v1"  # replaced per test by FakeModel
os.environ["MODEL_API_KEY"] = "x"
for _name in list(os.environ):
  if _name.startswith("PLE_") or _name in (
      "REASONING_EFFORT",
      "MAX_OUTPUT_TOKENS",
      "COMPACT_AT_TOKENS",
  ):
    del os.environ[_name]

import pytest  # noqa: E402

import fakes  # noqa: E402


def pytest_sessionstart(session):  # noqa: ARG001
  fakes.sweep_stale()


@pytest.fixture(scope="session")
def shim_dir(tmp_path_factory):
  """A dir with `python3`, `python` and `bash` sh shims for FakeSession."""
  if not fakes.have_sh():
    pytest.skip(f"MinGit sh.exe not found at {fakes.SH}")
  return fakes.make_shim_dir(str(tmp_path_factory.mktemp("shim")))


@pytest.fixture
def make_session(shim_dir):
  """Factory for FakeSession; every session's container dir is removed afterwards."""
  made = []

  def factory(instruction, **kwargs):
    session = fakes.FakeSession(instruction, shim_dir=shim_dir, **kwargs)
    made.append(session)
    return session

  yield factory
  for session in made:
    session.cleanup()


@pytest.fixture
def fake_model(monkeypatch):
  """A running FakeModel, wired into core.client for this test."""
  import core

  model = fakes.FakeModel().start()
  monkeypatch.setattr(core, "client", model.make_client())
  yield model
  model.stop()
