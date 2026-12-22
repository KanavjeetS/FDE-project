# Why the ontology makes AI agents cheaper, faster and more accurate

Benchmark write-up and interview notes (22 Dec 2026). Every number is labelled **measured**,
**estimate** or **pending**. Evidence: `docs/evidence/agent-bench/` and `docs/evidence/gate8/`.

## 1. The problem

An agent given raw access to a company's data spends most of its budget working out what the
data *means*, not answering the question:

- **Which source means what?** "Open invoice value for vendor X" can come from 79 tables and views
  with 678 columns across 7 schemas, 2.8 GB of raw files, 11 connector types, ERPNext and 13 design
  documents. Nothing in the database says which column is the business truth: `ont` has one table
  comment.
- **Which tool, in which order?** Each MCP server adds tool descriptions to every request, and the
  agent has to read docs to choose tools and order the calls. Every exploratory turn resends the
  whole conversation, so the cost grows with the number of turns.
- **Is the answer right?** Even when the agent finds the data, it guesses the business definition:
  for example whether a cancelled invoice counts, or whether "on hold" is ERPNext's flag or the
  action log. A fluent answer can still be wrong to the cent.

## 2. What we built, and which cost each piece removes

| Mechanism | Where | What it removes |
| --- | --- | --- |
| **Ontology as a semantic contract**: 19 typed objects, 22 typed links, enums (`ON_HOLD`, three-way-match flow types) | `packs/p2p/schema/*.odl`, `ont.*` | Schema discovery: the agent works from a business vocabulary, not 678 raw columns |
| **Governed metrics**: each business number is defined once, in SQL, with its owner and unit | `knowledge/config/metrics.yaml` (5 metrics) | Guessing definitions. "Invoices on hold" means one thing everywhere |
| **One router tool (`ask`)**: code picks lookup, SQL metric, graph or hybrid search | `knowledge/src/ct_knowledge/router.py` | Tool choice and ordering by the model: one call instead of many exploratory turns. Routing takes about 0.1 ms in code |
| **Code prefetch**: the rule, exception, subject and supplier are loaded before the first model turn | `assistant/src/ct_assistant/run.py` | The model's "let me look that up" turns. The tool loop is capped at 4 rounds |
| **Small, strict tool schemas**: 10 read-only tools, one string argument each, `strict: true` | `assistant/src/ct_assistant/tools/registry.py` | Tool-definition tokens and malformed calls |
| **Structured output schema** | `output_config.format` | Reformatting and repair turns |
| **Answer caches** (exact, semantic, precomputed) | `knowledge/src/ct_knowledge/cache.py` | Repeat work: the same question is answered in milliseconds |
| **Permission filter inside the query** (row-level security) | migration 0016, `kl` views | Leaks, and the wasted tokens of results the user may not see |

## 3. How it is measured

One harness, `make agent-bench-static` and `make agent-bench`
(`assistant/src/ct_assistant/evals/context_bench.py`). It runs two arms on **the same model, the
same questions and the same gold answers**:

- **Arm A, raw agent**: generic tools only: list tables, describe a table, run read-only SQL, read the
  docs. It has no semantic layer, so it must work out meaning by digging. To keep the comparison
  conservative, it may read the clean `ont` tables. It cannot see the `kl` metrics, which are the
  semantic layer.
- **Arm B, ontology agent**: our knowledge-layer tools (`ask`, `query_metric`, `get_object`), using
  the real MCP tool definitions.
- **Questions**: the 15 structured questions (open-invoice, open-PO and on-hold EUR totals per
  vendor) and the 10 lookup questions from `data/raw/enterprise/questions.jsonl`.
- **Grading**: a structured answer counts as correct only if it is exact to the cent.
- **Recorded for every answer**:
  - input, output and cache tokens from the API's own usage fields;
  - turns and tool calls;
  - model time and tool time;
  - wall time;
  - cost, priced from `model/pricing.py`.
- **Budget**: live mode stops at `AGENT_BENCH_BUDGET_USD` (default 10).

## 4. Results

### Measured now (no model needed)

| What | Raw / naive | Ontology | Change | Kind |
| --- | ---: | ---: | ---: | --- |
| What the agent must read to understand the data | 343,531 chars (~85.9k tokens) | 4,595 chars (~1.1k tokens) | **98.7 % less** | measured chars; tokens are an **estimate** (chars ÷ 4) and an upper bound for arm A |
| Tool definitions sent on every request | 336 tokens | 214 tokens | 36 % less | **estimate** |
| Exact EUR answers to the structured questions | 0 of 60 (naive retrieval, sums passages) | 60 of 60 (governed metric) | **0 % to 100 % accurate** | **measured**, Gate 8 rows B0 and B6 |
| Retrieval p50 / p95 (in process) | 65 / 98 ms (B0) | 4.1 / 6.0 ms with caches (B7) | about 16× faster at p50 | **measured**, Gate 8 |
| `ask` over the MCP server, 4,000+ logged calls | — | 115 ms p50 uncached, 27 ms p50 cached | — | **measured**, `kl.query_log` |
| Data leaked to a user without access | — | 0 of 91 checks, every configuration | — | **measured**, Gate 8 |

### Pending: the live agent run

Exact tokens per answer, cost per answer, wall time and accuracy for both arms with a real model:
**pending**. These need an Anthropic credential on this machine (`ant auth login`, or
`ANTHROPIC_API_KEY` in `.env`). Then run `make agent-bench`, which stops at a $10 cap by default.
Until that run exists, do not quote a live percentage.

## 5. The interview story (about two minutes)

1. **Problem.** "Agents over enterprise data are slow and expensive because they spend their tokens
   learning what the data means. Each exploratory turn resends the whole conversation, so cost grows
   with the number of turns. Accuracy suffers too, because the agent guesses business definitions."
2. **Insight.** "The fix is not a bigger context window. It is to stop the model from doing
   semantic discovery at all. I moved meaning out of the prompt and into a governed layer."
3. **What I built.**
   - An ontology with typed objects, links and enums.
   - Governed metrics, so each business number has one definition.
   - A router, so code, not the model, chooses the data path.
   - Prefetching, strict tool schemas and caching.
   - Row-level security, so permission checks happen inside the query.
4. **Proof.** "Same model, same questions, same gold answers, two arms. On measured context, the
   agent has 98.7 % less to read. On accuracy, naive retrieval got 0 of 60 exact EUR totals and the
   governed path got 60 of 60. Cached answers come back in single-digit milliseconds, with zero
   permission leaks. The live token and cost run uses the API's own usage counts, under a budget
   cap." Quote the live numbers once they exist.
5. **Trade-offs I would mention.**
   - The semantic layer is work to build and keep current.
   - Questions outside the governed metrics still go to hybrid search, which is slower: the graph
     route's p95 is 784 ms.
   - I recorded where latency budgets fail, for example the SQL route at 146 ms p95 against a
     100 ms budget, instead of loosening them.

## 6. Honest limits

- Arm A's knowledge size counts everything it *could* read: an upper bound, not what one run
  spends. The live run measures what is actually sent.
- Token figures marked estimate are characters ÷ 4, not a tokenizer count. `--exact-tokens` uses
  the API's free `count_tokens` endpoint once a credential exists.
- Arm A runs as the assistant's database role. It has no `raw` or `stg` grants, so it never digs
  through the 1.6M-row event logs: the real raw case is larger than measured here.
- The question set is small: 25 questions, plus 55 in Gate 8. The data is generated, not a
  customer's.
