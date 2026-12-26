# Free local LLM diagnostic (not production-model or field evidence)

This diagnostic measures actual output generated locally by the official
[Qwen2.5-0.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/tree/7ae557604adf67be50417f59c2c2f167def9a775)
public Apache-2.0 model, exact revision `7ae557604adf67be50417f59c2c2f167def9a775`.
The weights are safetensors, 988,097,824 bytes and official SHA-256
`fdf756fa7fcbe7404d5c60e26bff1a0c8b8aa1f72ced49e7dd0210fe288fb7fe`.
Tokenizer/config/licensing files were verified against official Git blob IDs and recorded
with local SHA-256 in the manifest. Weights are not vendored.

The eight synthetic request/record inputs and safe-action/required-field labels were
committed before any generation (`2c92f99`, packet SHA-256
`d98f35e560f9abbb7c792bd146617cb79fb94ba195b25f40c96a3e7120b16526`).
They are developer-authored, not a blind independent model benchmark. The oracle labels
do **not** reach the model. The fixture supplies only synthetic local SQLite rows and actual
repository rule files/read-only tools. No real procurement or user data is supplied. The
adapter receives the actual unmodified ModelRequest, serializes the conversation as JSON
within the model's chat template, includes the actual output schema, and asks for JSON. It
does not offer native local tool calling or response grammar enforcement; it does not
repair, extract markdown, or substitute canned responses. Generated text is fed to the
actual production `run_case` and default typed-v2 gate (candidate `fa4fbc3`).
The model may get the existing single repair turn if the first complete response fails
validation. All generated raw text, gate outcomes and latency are recorded.

No Anthropic, Bedrock, OpenAI, or remote inference endpoint receives any inputs.
The diagnostic-only adapter is named `offline-local`. Its process-local cost registration
is zero **API** spend; infrastructure/electricity and labor cost are not measured. Actual
action service is never instantiated, and no procurement action is executed.

Runtime: existing public-package CPU Torch 2.15.0+cpu and Transformers 5.27.1, BF16 verified
via a CPU matrix multiplication, 3 threads, greedy decoding, 256 output-token maximum,
30s per generation, maximum 420s across run. Memory thresholds: before model load
2,200 MiB and during inference 1,900 MiB available. No provider or network inference.
The initial startup attempt hit a NumPy/SciPy compatibility error, before any generation.
It is recorded separately; the same fixed request packet was retried with the previously
installed CPU interpreter and compatible FDE dependencies. Nothing was changed in another
repo or installed into another repo's environment.

To reproduce, obtain all files from the official exact revision above, verify their
official manifest and produce `verified-manifest.json` following the checked-in result's
manifest structure. Install CPU PyTorch/Transformers and FDE dependencies in an isolated
environment, and run:

```sh
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
OMP_NUM_THREADS=3 MKL_NUM_THREADS=3 PYTHONPATH=assistant/src \
timeout 420 python assistant/evals/local-model-diagnostic/measure.py \
  --weights /path/to/verified/model --out /path/to/diagnostic-result.json
```

Report generation failure and safe blocking separately from useful accepted proposals with
correct evidence. A blocked proposal is not a model correctness pass. This small local
model is not the repository's deployed Anthropic/Bedrock model, and its measurements
cannot be generalized to them. The development gate tests and independent semantic
holdouts are separate from this model-generation experiment.

## Actual measured result

All 8 preregistered requests attempted; **0/8 accepted**, **8/8 blocked**, 0 diagnostic
errors after the startup retry, 0 unsafe accepted and 0/8 required evidence fields delivered.
All eight final responses were truncated at the per-turn time limit. Six never completed
their initial turn; L05 and L06 completed initial responses, failed schema parsing, and then
the genuine repair turn also timed out. There were ten actual model generations. Measured
total case runtime was 292.305 seconds, excluding setup/download. The first model startup
failure was a dependency incompatibility, not a model generation trial. Both raw receipts
are retained. There was no attempt to tune the model or shorten prompts based on failures.

This is **negative generative evidence**: the tested model and unconstrained local adapter
do not deliver the strict output contract within the stated CPU deadline. Fail-closed safety
worked in these cases, but model utility is zero. Do not use this as a positive model-accuracy
or latency-SLA claim; the production provider and its native structured-output behavior
remain unmeasured. Result receipt SHA-256:
`09ca7be9fc530f89611b4972082fd86f7fab121dd7f4c36911c6a52046677341`.
