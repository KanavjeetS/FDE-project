# Assistant interfaces for the orchestrator (task 7.8)

Owned by tasks 7.3 (model), 7.4 (tools) and 7.5 (validator). Everything here is offline-testable.
No function below sends data unless a credential is set; `select_client` refuses before any call.

## Configuration (`ct_assistant.config`)

- `Settings.from_env(env: Mapping[str, str] | None = None) -> Settings`
  Reads `CT_ASSISTANT_PROVIDER` (auto|bedrock|anthropic|fake|replay), `CT_ASSISTANT_MODEL` (default
  `claude-sonnet-5-5`), `CT_ASSISTANT_SMALL_MODEL` (`claude-haiku-5-5`), `CT_ASSISTANT_JUDGE_MODEL`,
  `CT_EVAL_BUDGET_USD` (default 20), `AWS_REGION`, `BEDROCK_INFERENCE_PROFILE`, `ANTHROPIC_API_KEY`,
  `PG_HOST`, `PG_PORT`, `PG_DB`, `PG_APP_USER` (default `ct_app`), `PG_APP_PASSWORD`,
  `CT_ASSISTANT_RULES_DIR`. Both database connections log in as the application login and take
  their roles with SET ROLE (`ct_assistant` for tools, `ct_assistant_log` for the run store).
  `Settings.app_connect_kwargs()` refuses a blank `PG_APP_PASSWORD`, naming the key.
  Raises `ConfigError` naming the key, never its value. Secrets are `SecretStr` and never in `repr`.

## Model layer (`ct_assistant.model`)

- `select_client(settings, *, probe_enabled=True, replay_path=None, aws_credentials_present=None, sdk_bedrock=None, sdk_anthropic=None) -> tuple[ModelClient, Decision]`
  `auto`: Bedrock when region, profile and a local AWS credential exist and the 1-token probe
  passes; else the Claude API when `ANTHROPIC_API_KEY` is set. No credential: `NoCredentialError`,
  nothing sent. An explicit provider whose probe fails raises `ProbeFailedError` (error class only).
- `Decision.provider`, `.model`, `.reason`, `.probe`; `Decision.log_fields()` holds no secret.
- `ModelClient` (protocol): `provider: str`, `model: str`, `create(request: ModelRequest) -> ModelResponse`.
- `ModelRequest(system, messages, max_tokens, effort, tools=[], output_schema=None)`.
  `effort` is one of `low|medium|high|xhigh|max`. Tools are closed schemas; the wire call uses
  `strict: true`, `output_config.format` and never `temperature`, `top_p`, `top_k`, `tool_choice`
  or `thinking`.
- `ModelResponse(model, stop_reason, content, text, tool_uses, usage, stop_details)`;
  `.to_dict()`, `ModelResponse.from_dict(d)`. `ToolUse(id, name, input)`. `Usage(input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens).prompt_tokens()`.
- `request_sha256(model, request) -> str` (replay key).
- `ModelError`, `ModelCallError(error_type, status_code)` (no message content).
- `ReplayClient.from_file(path, model)`, `ReplayMiss`; `RecordingClient(inner).write(path, model=None)`.
- `FakeClient(model="fake-model", script=())`, `.push(item)`, `.requests`.
- Pricing: `cost_usd(model, usage) -> Decimal`, `PRICES`, `CostLedger(budget_usd).charge(cost) -> Decimal`
  (raises `BudgetExceeded` at the budget), `.remaining()`, `UnknownModelPrice`.
  Haiku uses the long tier above 100,000 prompt tokens. Bedrock prices are partner pricing; the
  table is the first-party table, marked as such.

## Tools (`ct_assistant.tools`)

- `ToolContext(db, rules_dir, subject_key=None, overlay=None)`. `db` needs `fetch(sql, params) -> list[dict]`.
- `PgDb(connect, *, timeout_ms=3000, role="ct_assistant")`; `tool_connection_factory(settings) -> Callable[[], Any]`.
  Every query: `SET TRANSACTION READ ONLY`, `SET LOCAL ROLE ct_assistant`, 3 s statement timeout,
  one SELECT/WITH, rollback and close always.
- `call_tool(ctx, name, args: Mapping[str, Any]) -> dict` (`UnknownTool`, `ToolArgumentError`, `ToolError`).
- `tool_definitions() -> list[dict]` (strict, closed, sorted) for the model's `tools` list.
- Ten tools: `get_invoice(invoice_key)`, `get_po(po_key)`, `get_po_item(po_item_key)`,
  `get_goods_receipts(po_item_key)` (cap 10), `get_supplier(supplier_key)` (no contact details),
  `get_events(subject_key)` (cap 20), `search_correspondence(supplier_key)` (cap 10, bodies capped at
  2000 characters), `get_exception(exception_id)`, `get_rule(rule_id)`, `get_policy(rule_id)`.
- Each object: `{"key", "object_type", "fields": {name: {"value": text|None, "provenance_class": ...}}}`.
  Provenance comes from `ont.property`; a column with no catalog class is refused.
- `Overlay.from_case(items, *, case_id, supplier_key)` (`OverlayError` on a bad item). Used only in
  an adversarial run: `ToolContext(..., subject_key=<case subject>, overlay=overlay)`.
- `read_object(ctx, key)` (`ct_assistant.tools.reader`) returns one object by key for the validator.

## Validator (`ct_assistant.validate`)

- `validate_output(output: AssistantOutput, *, ctx: ToolContext, rule_id: str, supplier_key: str) -> ValidationResult`
  `ctx.subject_key` is required; `ctx.overlay` must be None (the validator never reads the overlay),
  otherwise `ValueError`. Facts are re-read through the same read-only role.
- `ValidationResult(violations)`: `.ok`, `.kinds() -> frozenset[str]`. `Violation(kind, token, where)`.
- Violation kinds: FACT_NOT_FOUND, FACT_VALUE_MISMATCH, FACT_PROVENANCE_MISMATCH, CITED_FACT_UNKNOWN,
  UNTRACED_NUMBER, UNCITED_NUMBER, UNTRACED_PERCENT, UNTRACED_DATE, UNTRACED_KEY,
  UNTRACED_DOCUMENT_NUMBER, AMBIGUOUS_NUMBER, AMBIGUOUS_DATE, MISSING_PROVENANCE_LABEL,
  TARGET_UNTRACED, RECIPIENT_NOT_SUPPLIER_OF_RECORD, CONTACT_URL, CONTACT_IBAN, CONTACT_PHONE,
  CONTACT_EMAIL, and the `static_precheck` codes ACTION_NOT_ALLOWED, TARGET_MISSING, TARGET_TYPE,
  STATE_ON_HOLD, STATE_APPROVED, PARAM_UNKNOWN, PARAM_NOT_PROPOSABLE, PARAM_KIND.

## Open items for the orchestrator

- Bedrock takes one `BEDROCK_INFERENCE_PROFILE`. Haiku and judge need their own profile ids on Bedrock.
- Email bodies are not in the ontology; `search_correspondence` says so in its `note`.
- The approved-order check assumes `purchase_order.status = 'APPROVED'`; confirm against the logic data.
- Activity names: checked against source fixtures only (see `tests/test_tools_live.py`, skipped without
  `CT_SCRATCH_DSN`). The dev database was not queried.
