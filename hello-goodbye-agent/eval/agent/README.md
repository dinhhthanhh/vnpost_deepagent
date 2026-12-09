# Agent evaluation

End-to-end evaluation of the agent with an **LLM-as-judge**. It rebuilds the
**exact production agent** (same config as `agent_server.py` — system prompt,
postprocess, sampling params, MCP servers, remote agents, terminology), runs each
question through `agent.invoke`, then asks the LLM to score the answer 0–10
against a ground-truth answer. Because it reuses `agent_server`'s own building
blocks, the evaluated agent can't drift out of sync with production.

## Prerequisites

- The LLM server must be reachable (same `LLM_BASE_URL` / `MODEL_NAME` as the
  app's `.env`). This is an integration test, not a unit test.
- The eval dependencies (`pandas`, `openpyxl`) live in the `eval` dependency
  group, kept out of the production image. `uv run --group eval` installs them on
  first run.
- Run it inside the `hello-goodbye-agent` container, which has the venv:

```bash
docker exec hello-goodbye-agent sh -lc "uv run --group eval python eval/agent/eval_agent.py --input eval/agent/SAMPLE_eval_agent_input.xlsx"
```

The script locates the project root automatically (the directory holding
`agent_server.py`), so it can be launched from any working directory.
`--input`/`--output` are resolved against wherever you ran the command; the
default output is written next to the input as `<input>_results.xlsx`.

### Options

| Flag | Default | Meaning |
|------|---------|---------|
| `--input`, `-i` | (required) | Input `.xlsx` (columns `question`, `ground_truth`) |
| `--output`, `-o` | `<input>_results.xlsx` | Output `.xlsx` |
| `--concurrency`, `-c` | `64` | Number of questions run in parallel |
| `--judge-model` | `MODEL_NAME` | Model used as the judge |

## Input format

One row per question. Required columns:

- **`question`** — the user question sent to the agent.
- **`ground_truth`** — the reference answer the judge compares against.

See `SAMPLE_eval_agent_input.xlsx` for a filled-in example.

## Output — `results` sheet

| Column | Meaning |
|--------|---------|
| `question` / `ground_truth` | Copied from the input. |
| `llm_response` | The agent's full answer (or a traceback if the row errored). |
| `comment` | The judge's short comment (Vietnamese). `Error` if the row failed. |
| `score` | Judge score 0–10, or blank if the row failed. |

## Output — `summary` sheet

Aggregate over all rows:

- **Total questions / Scored / Errors** — row counts (errored rows are excluded
  from the score stats).
- **Mean / Median / Min / Max score** — over successfully scored rows.

## Notes

- OTEL is disabled in this script, so eval runs do **not** show up in Grafana as
  chatbot traffic.
- The judge shares the same LLM server and (by default) the same model as the
  agent. Pass `--judge-model` to use a different judge.
