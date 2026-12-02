# ple-harness

An entry for the [Physical-Engineering's Last Exam](https://ple-bench.com) harness competition: a Python harness that
works through each engineering task in five steps.

| Step | Model call | What it does |
|---|---|---|
| Inventory | no | Lists the task's files by folder (sizes, PDF page counts), flags documents that look like revisions of one another, previews short text files, and reports the tools and Python modules in the container. |
| Plan | yes, read-only | Reads the files and writes a plan that ends with a JSON checklist: each deliverable (path, format, contents), each hard constraint with its source, and the governing documents. |
| Work | yes | Produces the deliverables from the task, inventory, plan and checklist. |
| Check | no | Tests every deliverable path in the container: it exists, is not empty, is a valid file of its format, and changed since the task started. |
| Verify | yes, read-only | A fresh agent opens each deliverable, recomputes key numbers and checks each hard constraint; its findings and the check's go back to the worker (up to 2 rounds). |

The agent core (`core.py`) is the kit's `custom-openai` sample with role support added, so the harness runs on any
`google-cloud/<id>` model through the OpenAI-compatible endpoint, with streaming, retries, context compaction, MCP
tools and Claude prompt-cache marks.

## Files

| File | Purpose |
|---|---|
| `submission.yaml` | Model, install and start commands, step settings |
| `serve.py` | The five steps and their time budget |
| `core.py` | Tool-calling agent (from the kit's `custom-openai`, Apache-2.0) |
| `checks.py` | Deliverable paths from the task text, and the in-container file check |
| `inventory.py` | The in-container file inventory |
| `taskbridge.py` | The competition protocol (from the kit, unchanged) |
| `tests/` | Offline tests: a fake task container and a scripted fake model, no keys or Docker needed |

## Settings (`env:` in `submission.yaml`)

| Variable | Default | Effect |
|---|---|---|
| `PLE_MODE` | `full` | `single` runs the plain `custom-openai` loop (the ablation baseline) |
| `PLE_INVENTORY` | `1` | `0` skips the inventory |
| `PLE_PLAN` | `1` | `0` skips the planner |
| `PLE_CHECK` | `1` | `0` skips the file check |
| `PLE_VERIFY_ROUNDS` | `2` | Verify-and-fix rounds; `0` turns the verifier off |
| `PLE_PLAN_SHARE` | `0.1` | Share of the task time the planner may use |
| `PLE_CHECK_SHARE` | `0.3` | Share of the task time kept for checking and fixing |
| `PLE_TOKEN_BUDGET` | `0` (no limit) | Tokens per task (prompt + completion, all agents) for local runs on a metered endpoint: the planner wraps up at 15% of it, the worker at 80%, no verifier starts past 85%, and fixes may use the rest |
| `MAX_OUTPUT_TOKENS`, `COMPACT_AT_TOKENS`, `REASONING_EFFORT` | as in `custom-openai` | Model call settings |

## Run

```bash
# offline tests (Python 3.10+, openai, websockets, pytest)
python -m pytest tests -q

# from the competition kit's root, with this folder as its own git repository
uv run python -m kit check ../ple-harness --cancel-test
uv run python eval/run.py ../ple-harness --env-file local.env --tasks <task-id>
```

## License

Apache 2.0 (see `LICENSE`).
