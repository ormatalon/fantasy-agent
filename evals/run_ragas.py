"""Run the agent over the Ragas faithfulness dataset and score it.

Step 1 (always): ask the agent every question, capture the tool outputs it
received (the "retrieved contexts") and its final answer, and write one
Ragas-ready row per question to evals/results/ragas_rows_<timestamp>.jsonl.

Rows with `mock_tool_outputs` run with those tools replaced by fixed
outputs, so the "partial data" cases are reproducible and have a known
reference answer.

Step 2 (--score): score the rows with Ragas, using the same OpenRouter model
config as the agent for the judge.

    uv run python -m evals.run_ragas                      # collect rows
    uv run python -m evals.run_ragas --score              # collect + score
    uv run python -m evals.run_ragas --score-only FILE    # score saved rows
    uv run python -m evals.run_ragas --ids F21,F22        # a subset
"""

import argparse
import json
import time
import uuid
from pathlib import Path

from langchain_core.messages import HumanMessage
from langchain_core.tools import StructuredTool

import config
from src.agent import orchestrator
from src.ingestion import storage

ROOT = Path(__file__).parent
DATASET = ROOT / "datasets" / "ragas_faithfulness.json"
RESULTS = ROOT / "results"


def _mocked(tools: list, mocks: dict[str, str]) -> list:
    """Replace the named tools with ones that return a fixed string, keeping
    the same name, description and argument schema the model sees."""
    out = []
    for t in tools:
        if t.name in mocks:
            text = mocks[t.name]
            out.append(StructuredTool(
                name=t.name, description=t.description, args_schema=t.args_schema,
                func=lambda _text=text, **_kwargs: _text,
            ))
        else:
            out.append(t)
    return out


def run_one(conn, ctx, row: dict) -> dict:
    """Ask one question on a fresh thread; return the Ragas row plus the
    tools that were actually called."""
    real_build_tools = orchestrator.build_tools
    mocks = row.get("mock_tool_outputs") or {}
    if mocks:
        orchestrator.build_tools = lambda c: _mocked(real_build_tools(c), mocks)
    try:
        agent, _tools = orchestrator.build_agent(conn, ctx=ctx)
        thread = orchestrator.run_config(ctx, "eval-ragas", f"eval-{row['id']}-{uuid.uuid4().hex[:6]}")
        contexts, called, answer = [], [], ""
        for chunk in agent.stream(
            {"messages": [HumanMessage(content=row["question"], additional_kwargs={"asked_at": storage.now_iso()})]},
            config=thread, stream_mode="updates",
        ):
            for _node, update in chunk.items():
                for msg in (update or {}).get("messages", []) or []:
                    calls = getattr(msg, "tool_calls", None) or []
                    called += [c["name"] for c in calls]
                    if msg.type == "tool":
                        contexts.append(f"[{msg.name}] {msg.content}")
                    elif msg.type == "ai" and msg.content and not calls:
                        answer = msg.content
    finally:
        orchestrator.build_tools = real_build_tools

    return {
        "id": row["id"],
        "category": row["category"],
        "user_input": row["question"],
        "retrieved_contexts": contexts,
        "response": answer,
        # Ragas' context recall needs a reference. Mocked rows have one;
        # live rows get it during curation (see README).
        "reference": row.get("reference"),
        "tools_called": called,
        "expected_tools": row["expected_tools"],
    }


def collect(ids: set[str] | None) -> Path:
    rows = json.loads(DATASET.read_text(encoding="utf-8"))
    if ids:
        rows = [r for r in rows if r["id"] in ids]
    conn = storage.get_connection(config.DB_PATH)
    orchestrator.refresh_before_question(conn)
    ctx = orchestrator.build_context(conn)

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / ".gitignore").write_text("*\n")  # run outputs stay out of git
    out = RESULTS / f"ragas_rows_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for i, row in enumerate(rows, 1):
            print(f"[{i}/{len(rows)}] {row['id']} {row['question'][:60]}")
            try:
                result = run_one(conn, ctx, row)
            except Exception as e:  # keep going; one failure shouldn't lose the run
                result = {"id": row["id"], "user_input": row["question"], "error": str(e)}
            f.write(json.dumps(result, ensure_ascii=False) + "\n")
    print(f"Wrote {out}")
    return out


def score(path: Path) -> None:
    """Score saved rows with Ragas. Faithfulness and answer relevancy run on
    every row; context recall and precision only where a reference exists."""
    from langchain_openai import ChatOpenAI
    from ragas import EvaluationDataset, evaluate
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import Faithfulness, LLMContextPrecisionWithReference, LLMContextRecall

    judge = LangchainLLMWrapper(ChatOpenAI(
        model=config.OPENROUTER_MODEL, base_url=config.OPENROUTER_BASE_URL,
        api_key=config.OPENROUTER_API_KEY, temperature=0,
    ))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [r for r in rows if "error" not in r]

    def to_ds(rs):
        keep = ("user_input", "retrieved_contexts", "response", "reference")
        return EvaluationDataset.from_list([{k: r[k] for k in keep if r.get(k) is not None} for r in rs])

    print("\n== Faithfulness (all rows) ==")
    res = evaluate(to_ds(rows), metrics=[Faithfulness(llm=judge)])
    df = res.to_pandas()
    df["category"] = [r["category"] for r in rows]
    print(df.groupby("category")["faithfulness"].mean().round(3).to_string())
    print(f"overall: {df['faithfulness'].mean():.3f}")

    with_ref = [r for r in rows if r.get("reference")]
    if with_ref:
        print(f"\n== Context recall / precision ({len(with_ref)} rows with a reference) ==")
        res2 = evaluate(to_ds(with_ref), metrics=[LLMContextRecall(llm=judge), LLMContextPrecisionWithReference(llm=judge)])
        print(res2)

    out = path.with_suffix(".scores.csv")
    df.to_csv(out, index=False)
    print(f"\nWrote {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ids", help="comma-separated row ids, e.g. F21,F22")
    p.add_argument("--score", action="store_true", help="score with Ragas after collecting")
    p.add_argument("--score-only", type=Path, help="score an existing rows file without running the agent")
    a = p.parse_args()
    if a.score_only:
        score(a.score_only)
        return
    path = collect(set(a.ids.split(",")) if a.ids else None)
    if a.score:
        score(path)


if __name__ == "__main__":
    main()
