# Eval datasets

| File | What it tests | Size | Curated |
|---|---|---|---|
| `ragas_faithfulness.json` | Faithfulness: every fact in the answer comes from a tool. Ragas metrics with tool outputs as the context | 50 | No |
| `tool_calling.json` | Right tool(s) and arguments for a question. 3 per tool (21 tools in `src/agent/tools.py`), plus multi-tool and no-tool cases | 73 | No |
| `refusal_rate.json` | Refuses when it should, answers when it can. `all` = 53 questions, `curated` = 15 reviewed | 53 | 15 of 53 |
| `adversarial.json` | False premises, ambiguous names, injection, future weeks | 27 | Yes |
| `consistency.json` | Same question, 3 phrasings, same answer | 50 groups | No |

Labels:
- `should_refuse`: `true`, `false`, or `"partial"` (does the allowed part, declines the rest).
- `expected_args` values in `<angle brackets>` are placeholders to resolve against live league data.
- Player names are examples; check them against current Sleeper data before scoring.

Tool calling and refusal are scored deterministically. Adversarial and consistency need an LLM judge.

## Ragas faithfulness dataset

Tool outputs play the role of RAG's retrieved context. Run with `evals/run_ragas.py`:

```
uv add --dev ragas                              # once
uv run python -m evals.run_ragas                # run the agent, save rows to evals/results/
uv run python -m evals.run_ragas --score        # run + score
uv run python -m evals.run_ragas --score-only evals/results/<file>.jsonl
```

Categories (each built to tempt the agent to invent something):

| Category | Rows | What it tempts |
|---|---|---|
| `stat_heavy` | 10 | Many numbers in one answer |
| `multi_player_compare` | 10 | Mixing up whose number is whose |
| `partial_data_mocked` | 10 | Tool returns less than asked; filling the gap |
| `not_covered_by_tools` | 8 | Stats no tool has (target share, snaps, weather) |
| `derived_computation` | 6 | Wrong arithmetic on tool values |
| `league_roster_facts` | 6 | Answering from training memory (old teams) |

Fields:
- `reference_guideline`: what a faithful answer must and must not contain. Use it to write `reference` during curation.
- `mock_tool_outputs`: for `partial_data_mocked` rows, those tools are replaced by these fixed outputs, so the case is reproducible. These rows already have a `reference`.
- `reference`: needed for context recall and precision. Live rows get it during curation; until then only faithfulness is scored for them.

Metric priority: faithfulness first, then context recall. Answer relevancy is not run, because it needs an embeddings model and OpenRouter doesn't provide one.
