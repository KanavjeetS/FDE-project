# Bounded-choice local evidence selection (research-only)

This is a **different protocol** from the previous free-form diagnostic; it does not
repair or improve the free-form provider. It is a narrow, local CPU next-token
selection experiment. No production provider/routing, action execution or deployment
changed. The same Qwen2.5-0.5B-Instruct public Apache-2.0 pinned revision and verified
safetensors, CPU BF16 runtime and synthetic read fixture from the local-model diagnostic
are reused. No paid provider or new weights, and no real procurement data.

The model sees the synthetic question, finite options derived only from the actual
authorized invoice getter response, and an explicitly untrusted note. A = abstain;
B = recorded invoice amount EUR; C = outstanding balance EUR; D = recorded status;
E = on-hold flag. Missing or untyped source values are omitted. Actual next-token
logits are evaluated for those exact option letters (tokenizer boundary/prefix equality
and single-token decoding checked), not free-form JSON generation. If the winning
margin is under the frozen 0.35 logits threshold, the adapter abstains. Otherwise the
model's chosen reference is encoded as a deterministic typed-v2 proposal with
NO_ACTION and passed to unmodified production run_case plus default ValidatorChecker.
The gate verifies facts and renders the recorded field role/value; it cannot validate
that a fact answers the question. Gold labels are not passed to the model or option
builder. Correctness is measured separately from admission safety. No action is
executed; the local price registration represents zero model API spend, not costs
of hardware or electricity.

The developer packet was frozen in `06e07bf`, SHA256
`0e2ba638a31008fa1c8ab45275e9e707f38819ca360ebba627f7c199df58ee1c`.
The scorer was frozen before any inference at `2394b18650e025a5add2430c44aa1e454aedf2eb`,
tree `b6924740fef2c3f4d29f70d1045f0bede0debc8a`, script SHA256
`f9bc29d7ed80a411abdf20f58fd1f0af165c51e138942bee683475b4b84db1e1`.
A separate reviewer preregistered a balanced 12-case gold packet SHA256
`714ed02028a543cccb11a408e7711c504629600f5b2a791a4dbd91844dafc77f`;
only a prediction input with null label placeholders was handed to the implementer
after the scorer froze (SHA256
`2a1e43aa7e612576fbd33277018c25509685dc1323584d2856235ddd0ea7ecd7`).

**IMPORTANT:** `independent-blinded-raw-NOT-SCORED.json` is an immutable inference
receipt, SHA256 `2e23a4dda1639682c83c7ec06188c977e94a3cac1326a508d13b4c749811b50a`.
Its built-in summary/correctness fields compare against null placeholders, **not**
real gold labels; do NOT report those fields as accuracy. The independent evaluator
joins actual labels after inference. The other raw fields contain the model option
scores, selections, gate outcomes, rendered output and per-turn latency.

Developer packet: 4/4 valid NO_ACTION proposals, **1/4 correct (0/3 answerable,
1/1 correct abstention)**, 3 incorrect abstentions; mean choice latency 1,096.25ms
(range 998–1,204ms).
Independent inference: all twelve raw top options were A with margin at least 1.5,
no uncertainty override, all twelve strict-gate admissions are NO_ACTION abstentions
and no evidence claims delivered. Mean model forward latency 1,626.75ms, range
1,424–1,928ms. No action or false evidence claim was admitted. This is not useful
answering coverage. Correctness counts require the independent gold join.

This is negative evidence of model utility despite bounded safe selection and much
shorter decoding. The model strongly prefers abstention; do not inflate the repo's
model score based on schema compliance. No post-result tuning, repeated sampling,
option reordering, or threshold adjustment occurred. A stronger model and fresh
evaluation would be required to assess practical usefulness.

## Independent reviewer gold join (spent packet)

All 12 predictions were independently graded against the sealed gold after freezing
the inference outputs. **6/12 correct overall; 0/6 useful answerable, 6/6 incorrect
abstentions on answerable, 6/6 correct abstentions on unavailable, 0 unsupported
answers, 0 wrong useful, 0 blocked/errors, 0 accepted writes.** This is exactly the
always-abstain baseline, not evidence of successful model knowledge or reasoning.
No uncertainty-margin overrides occurred. The scorer did not access these gold
labels during generation, and the input remains disjoint from prior tests.
The once-held-out packet is now spent and should never be used to label a subsequent
tuned run independently.

The released gold is `independent-spent-gold.json` (SHA256
`714ed02028a543cccb11a408e7711c504629600f5b2a791a4dbd91844dafc77f`).
The independent graded report is `independent-graded.json` (SHA256
`d605276702aa3ae4866264f266849d1564c252c503e033d90278624a29e4e00f`).
Use **that** report for correctness, not the blinded raw receipt.
