"""End-to-end agent evaluation using an LLM-as-judge.

Reads an Excel file of questions and ground-truth answers, rebuilds the **exact
same agent as production** (same config as ``agent_server.py``: system prompt,
postprocess, sampling params, MCP servers, remote agents, terminology), calls
``agent.invoke`` for each question, then uses the LLM itself as a judge to score
0-10 with a short comment. Results are written to Excel with:

  - ``results`` sheet: question, ground truth, agent answer, comment, score.
  - ``summary`` sheet: count, mean / median / min / max score, number of errors.

USAGE (needs a live LLM server, same as the app's .env). The script locates the
project root automatically, so it can be run from any working directory, e.g.
from inside hello-goodbye-agent:

    uv run --group eval python eval/agent/eval_agent.py \
        --input eval/agent/SAMPLE_eval_agent_input.xlsx

Required input columns: ``question`` and ``ground_truth``.
"""

import argparse
import asyncio
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

import pandas as pd

# ---------------------------------------------------------------------------
# Path bootstrap: this script lives in the eval/agent/ subfolder of the project.
#   1) Walk up the parent directories to find the project root (the dir holding
#      agent_server.py), then add it to sys.path so agent_server/config import.
#   2) agent_server reads files relative to the CWD (system_prompt.md,
#      terminology.json) and launches mcp_server via "python -m mcp_server", so
#      we chdir to the project root. Keep the original CWD (_ORIG_CWD) to resolve
#      --input/--output against wherever the user ran the command.
# ---------------------------------------------------------------------------
_ORIG_CWD = Path.cwd()
_PROJECT_ROOT = next(
    (p for p in Path(__file__).resolve().parents if (p / "agent_server.py").is_file()),
    None,
)
if _PROJECT_ROOT is None:
    raise RuntimeError(
        "Could not find 'agent_server.py' in any parent of eval_agent.py."
    )
sys.path.insert(0, str(_PROJECT_ROOT))
os.chdir(_PROJECT_ROOT)

# IMPORTANT: disable OTEL BEFORE importing agent_server. When otel_exporter_endpoint
# is set, importing agent_server installs a global OTLP exporter and every agent
# span would be pushed to Grafana as if it were real chatbot traffic. Set the
# endpoint empty (env vars take precedence over .env) so no exporter is installed,
# and OTEL_SDK_DISABLED to make all telemetry a no-op.
os.environ["OTEL_EXPORTER_ENDPOINT"] = ""
os.environ["OTEL_SDK_DISABLED"] = "true"

# Windows console defaults to cp1252 -> printing Vietnamese fails. Force UTF-8.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from openai import AsyncOpenAI

from agent.agent import Agent
from config import settings

# Reuse the exact agent-config pieces from agent_server so eval stays in sync with
# production (system prompt, postprocess). Importing agent_server also loads
# system_prompt.md and sets up logging - harmless for eval.
import agent_server


async def build_agent(client: AsyncOpenAI) -> Agent:
    """Build the agent identically to agent_server.py's lifespan.

    Only difference: no /a2a or /chat mount (eval only needs agent.invoke) and no OTEL.
    """
    return await Agent.create(
        openai_client=client,
        model_name=settings.model_name,
        temperature=settings.default_temperature,
        top_k=settings.default_top_k,
        top_p=settings.default_top_p,
        min_p=settings.default_min_p,
        presence_penalty=settings.default_presence_penalty,
        frequency_penalty=settings.default_frequency_penalty,
        repetition_penalty=settings.default_repetition_penalty,
        reasoning_effort=settings.default_reasoning_effort,
        get_system_message=agent_server.get_system_message,
        postprocess_func=agent_server.postprocess_func,
        stdio_mcp_server_commands=[["python", ["-m", "mcp_server"]]],
        sse_mcp_server_urls=[],
        streamable_http_mcp_server_urls=[],
        remote_agent_urls=settings.remote_agent_urls,
        default_allowed_agents=settings.default_allowed_agents,
        terminology_file=settings.terminology_file,
    )


async def evaluate_response(
    client: AsyncOpenAI,
    judge_model: str,
    question: str,
    llm_response: str,
    ground_truth: str,
) -> dict[str, Any]:
    """Score the agent's answer against the ground truth via LLM-as-judge.

    Args:
        client: AsyncOpenAI client (shares the LLM server with the agent).
        judge_model: Model name used as the judge.
        question: The question.
        llm_response: The answer produced by the agent.
        ground_truth: The reference answer to compare against.

    Returns:
        dict with two keys:
            - "comment" (str): a short comment in Vietnamese.
            - "score" (int): 0 (fully wrong) to 10 (fully correct).
    """
    # The prompt is in Vietnamese on purpose: the agent answers in Vietnamese, so
    # the judge is instructed to reason and comment in the same language.
    prompt = f"""Bạn là một giám khảo. Hãy so sánh câu trả lời của mô hình với đáp án chuẩn.

Yêu cầu:
- Viết nhận xét ngắn gọn về độ chính xác và đầy đủ của câu trả lời. Nhận xét phải viết bằng **tiếng Việt**.
- Cho một điểm số từ 0 (sai hoàn toàn) đến 10 (đúng hoàn toàn).

Trả lời dưới dạng json, ví dụ:
{{ "comment":"Câu trả lời của mô hình hoàn toàn sai: Thủ đô của Việt Nam là Hà Nội, không phải TP Hồ Chí Minh.", "score":0 }}

Câu hỏi: {question}

Đáp án chuẩn:
{ground_truth}

Câu trả lời của mô hình:
{llm_response}
"""

    response = await client.responses.create(
        model=judge_model,
        input=prompt,
        temperature=0,
        store=False,
        text={
            "format": {
                "type": "json_schema",
                "name": "evaluation_schema",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "comment": {"type": "string"},
                        "score": {"type": "integer", "minimum": 0, "maximum": 10},
                    },
                    "required": ["comment", "score"],
                    "additionalProperties": False,
                },
            }
        },
    )
    return json.loads(response.output_text)


async def evaluate(args) -> None:
    input_path = resolve_user_path(args.input)
    df = pd.read_excel(input_path)
    df.columns = [str(c).strip() for c in df.columns]
    for col in ("question", "ground_truth"):
        if col not in df.columns:
            print(f"ERROR: input file must have a '{col}' column.", file=sys.stderr)
            sys.exit(1)

    # api_key="" + header `apikey`: không gửi `Authorization` (xem agent_server.py).
    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key="",
        default_headers={"apikey": settings.llm_api_key} if settings.llm_api_key else None,
    )
    judge_model = args.judge_model or settings.model_name

    print("Building agent (same config as agent_server.py)...")
    agent = await build_agent(client)

    sem = asyncio.Semaphore(args.concurrency)
    n = len(df)

    async def handle_row(idx: int, row: pd.Series):
        async with sem:  # cap concurrent agent runs at args.concurrency
            question = str(row["question"])
            ground_truth = str(row["ground_truth"])
            try:
                result = await agent.invoke([{"role": "user", "content": question}])
                llm_response = result[-1]["content"]
                eval_result = await evaluate_response(
                    client, judge_model, question, llm_response, ground_truth
                )
                comment, score = eval_result["comment"], eval_result["score"]
                print(f"[{idx + 1}/{n}] score={score} :: {question[:55]}")
                return idx, llm_response, comment, score
            except Exception:
                # On failure store the traceback as the answer, mark score as None
                # so it is excluded from summary metrics.
                print(f"[{idx + 1}/{n}] ERROR :: {question[:55]}", file=sys.stderr)
                return idx, traceback.format_exc(), "Error", None

    try:
        results = await asyncio.gather(
            *(handle_row(idx, row) for idx, row in df.iterrows())
        )
    finally:
        await agent.close()

    results.sort(key=lambda r: r[0])
    df["llm_response"] = [r[1] for r in results]
    df["comment"] = [r[2] for r in results]
    df["score"] = [r[3] for r in results]

    summary_df = build_summary(df)

    output = resolve_user_path(args.output) if args.output else _default_output(input_path)
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="results", index=False)
        summary_df.to_excel(writer, sheet_name="summary", index=False)
    print(f"\nWrote results: {output}")
    print(summary_df.to_string(index=False))


def build_summary(df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate scores: count, number of errors, mean / median / min / max."""
    # Coerce to numeric; failed rows (score None / "Error") drop out of the stats.
    scores = pd.to_numeric(df["score"], errors="coerce").dropna()
    n_total = len(df)
    n_error = int(df["score"].isna().sum())
    n_scored = len(scores)

    metrics = [
        ("Total questions", str(n_total)),
        ("Scored", str(n_scored)),
        ("Errors (not scored)", str(n_error)),
        ("Mean score", f"{scores.mean():.2f}" if n_scored else "N/A"),
        ("Median score", f"{scores.median():.2f}" if n_scored else "N/A"),
        ("Min score", f"{scores.min():.0f}" if n_scored else "N/A"),
        ("Max score", f"{scores.max():.0f}" if n_scored else "N/A"),
    ]
    return pd.DataFrame(metrics, columns=["metric", "value"])


def resolve_user_path(path_str: str) -> Path:
    """Resolve a user-supplied path against the original CWD (before chdir to root)."""
    p = Path(path_str)
    return p if p.is_absolute() else (_ORIG_CWD / p)


def _default_output(input_path: Path) -> Path:
    """Default output file: next to the input, with a _results suffix."""
    return input_path.with_name(input_path.stem + "_results" + (input_path.suffix or ".xlsx"))


def parse_args():
    p = argparse.ArgumentParser(description="Evaluate the agent end-to-end (LLM-as-judge).")
    p.add_argument("--input", "-i", required=True, help="Input Excel file (columns: question, ground_truth).")
    p.add_argument("--output", "-o", default=None, help="Output Excel file (default: <input>_results.xlsx).")
    p.add_argument("--concurrency", "-c", type=int, default=64, help="Number of questions to run in parallel (default 64).")
    p.add_argument("--judge-model", default=None, help="Model to use as judge (default: MODEL_NAME).")
    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(evaluate(parse_args()))
