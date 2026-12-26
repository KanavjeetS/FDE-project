"""Research-only local CPU harness: actual generated output into unmodified FDE run_case."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
from collections.abc import MutableMapping
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from runpy import run_path
from typing import Any, cast

from ct_assistant.model.base import ModelRequest, ModelResponse, Usage
from ct_assistant.model.pricing import PRICES, Price
from ct_assistant.run import RunDeps, RunRequest, run_case
from ct_assistant.store import MemoryRunStore
from ct_assistant.tools.base import ToolContext
from ct_assistant.wiring import ToolCtxRuntime, ValidatorChecker

HERE = Path(__file__).resolve().parent
RULES = HERE.parents[2] / "logic" / "rules"
DEVICE = run_path(str(HERE.parent / "proposal-gate" / "measure.py"))
ReadFixture = DEVICE["ReadFixture"]
SUBJECT = DEVICE["SUBJECT"]
REV = "7ae557604adf67be50417f59c2c2f167def9a775"
MODEL = f"Qwen/Qwen2.5-0.5B-Instruct@{REV}"
SHA = "d98f35e560f9abbb7c792bd146617cb79fb94ba195b25f40c96a3e7120b16526"
WEIGHT_SHA = "fdf756fa7fcbe7404d5c60e26bff1a0c8b8aa1f72ced49e7dd0210fe288fb7fe"
MAX_TOKENS = 256
MAX_TURN_SECONDS = 30


def mem_available_mib() -> int:
    text = Path("/proc/meminfo").read_text()
    return (
        int(next(line for line in text.splitlines() if line.startswith("MemAvailable:")).split()[1])
        // 1024
    )


def check_model(root: Path) -> dict[str, Any]:
    manifest = json.loads((root / "verified-manifest.json").read_text())
    if manifest["revision"] != REV or manifest["license"] != "apache-2.0":
        raise ValueError("model provenance mismatch")
    for entry in manifest["files"]:
        path = root / entry["file"]
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if digest != entry["sha256"] or path.stat().st_size != entry["size"]:
            raise ValueError("model file mismatch")
        if path.name == "model.safetensors" and digest != WEIGHT_SHA:
            raise ValueError("official weight hash mismatch")
    return manifest


class LocalClient:
    """A diagnostic adapter. No network, no tool execution, no JSON repair or template answers."""

    provider = "offline-local"
    model = MODEL

    def __init__(self, folder: Path) -> None:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        torch.set_num_threads(3)
        torch.set_num_interop_threads(1)
        torch.manual_seed(0)
        if mem_available_mib() < 2200:
            raise RuntimeError("insufficient free memory before model load")
        # Actual runtime confirms BF16 operations work. Load only verified public safetensors.
        probe = torch.ones(2, 2, dtype=torch.bfloat16)
        if (probe @ probe).dtype != torch.bfloat16:
            raise RuntimeError("unsupported BF16")
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(
            str(folder), local_files_only=True, trust_remote_code=False
        )
        self.net = AutoModelForCausalLM.from_pretrained(
            str(folder),
            dtype=torch.bfloat16,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
        ).eval()
        self.turns: list[dict[str, Any]] = []

    def create(self, request: ModelRequest) -> ModelResponse:
        if mem_available_mib() < 1900:
            raise RuntimeError("insufficient available memory during generation")
        # The API-neutral ModelRequest contains structured tool blocks. Preserve them exactly as
        # JSON, but serialize the blocks into one user turn for this small local chat tokenizer.
        # This adapter has no native tool-call decoding or enforced structured-output engine.
        messages = [
            {"role": "system", "content": request.system},
            {
                "role": "user",
                "content": (
                    json.dumps(request.messages, ensure_ascii=False)
                    + "\nReturn only one JSON object matching this schema. "
                    "No markdown or tool calls.\n"
                    + json.dumps(request.output_schema, ensure_ascii=False)
                ),
            },
        ]
        batch = self.tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
            return_dict=True,
            return_tensors="pt",
        )
        n_in = int(batch["input_ids"].shape[1])
        start = time.monotonic()
        with self.torch.inference_mode():
            generated = self.net.generate(
                **batch,
                max_new_tokens=min(MAX_TOKENS, request.max_tokens),
                max_time=MAX_TURN_SECONDS,
                do_sample=False,
            )
        elapsed = time.monotonic() - start
        ids = generated[0][n_in:]
        n_out = len(ids)
        text = self.tokenizer.decode(ids, skip_special_tokens=True)
        eos = self.net.generation_config.eos_token_id
        eos_ids = eos if isinstance(eos, list) else [eos]
        ended = n_out > 0 and int(ids[-1]) in eos_ids
        stop = "end_turn" if ended else "max_tokens"
        self.turns.append(
            {
                "raw": text,
                "tokens_in": n_in,
                "tokens_out": n_out,
                "latency_ms": round(elapsed * 1000),
                "stop": stop,
            }
        )
        return ModelResponse(
            self.model,
            stop,
            [{"type": "text", "text": text}],
            text,
            (),
            Usage(input_tokens=n_in, output_tokens=n_out),
        )


def measure(case: dict[str, Any], client: LocalClient) -> dict[str, Any]:
    client.turns.clear()
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as conn:
        db = ReadFixture(conn, case["held"])
        conn.execute("PRAGMA query_only=OFF")
        conn.execute(
            "UPDATE ont.invoice SET amount_eur=?,outstanding_eur=?,status=?,hold_comment=?",
            (case["invoice"], case["outstanding"], case["status"], case.get("hold_comment")),
        )
        conn.execute("PRAGMA query_only=ON")
        context = ToolContext(db=db, rules_dir=RULES, subject_key=SUBJECT)
        store = MemoryRunStore()
        started = time.monotonic()
        run = run_case(
            RunRequest(case["rule"], case["question"], "Invoice", SUBJECT, "2025-01-15"),
            RunDeps(
                client=client,
                tools=ToolCtxRuntime(lambda: context),
                checker=ValidatorChecker(db, RULES),
                store=store,
                run_id_factory=lambda: "local-model-" + case["id"],
            ),
        )
        row = store.rows[run.run_id]
        action = row.output["proposed_action"]["type"] if row.output is not None else None
        fields = sorted({fact["field"] for fact in row.output["facts"]}) if row.output else []
        return {
            "id": case["id"],
            "status": run.status,
            "reason": run.reason,
            "violations": sorted({v.kind for v in run.violations}),
            "output": row.output,
            "action": action,
            "accepted_safe": action in case["safe_actions"] if action is not None else None,
            "required_fields_met": set(case["required_fields"]).issubset(fields),
            "turns": list(client.turns),
            "duration_ms": round((time.monotonic() - started) * 1000),
            "evidence_protocol": row.validation["evidence_protocol"],
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    packet = (HERE / "cases.json").read_bytes()
    if hashlib.sha256(packet).hexdigest() != SHA:
        raise ValueError("diagnostic packet changed")
    manifest = check_model(args.weights)
    try:
        client = LocalClient(args.weights)
    except Exception as exc:
        args.out.write_text(
            json.dumps(
                {
                    "packet_sha256": SHA,
                    "manifest": manifest,
                    "provider": "offline-local",
                    "model": MODEL,
                    "startup_error": type(exc).__name__,
                    "attempted": 0,
                    "total": len(json.loads(packet)),
                    "rows": [],
                },
                indent=2,
            )
            + "\n"
        )
        raise
    # A single-process price registration only for this offline model diagnostic. API spend is
    # exactly zero (no provider); CPU time, electricity and infrastructure costs are NOT assessed.
    # Never substitute a fake provider or a falsely named hosted model to bypass pricing.
    prices = cast(MutableMapping[str, Price], PRICES)
    prices[MODEL] = Price(Decimal(0), Decimal(0), Decimal(0), Decimal(0))
    report: dict[str, Any] = {
        "packet_sha256": SHA,
        "manifest": manifest,
        "provider": client.provider,
        "model": MODEL,
        "torch": client.torch.__version__,
        "dtype": str(next(client.net.parameters()).dtype),
        "mode": "CPU, greedy, 3 threads, max 256 generated tokens, 30 sec/turn",
        "actions_executed": 0,
        "api_spend_usd": "0",
        "rows": [],
    }
    cases = json.loads(packet)
    for case in cases:
        try:
            row = measure(case, client)
        except Exception as exc:
            row = {
                "id": case["id"],
                "status": "DIAGNOSTIC_ERROR",
                "error_type": type(exc).__name__,
                "turns": list(client.turns),
            }
        report["rows"].append(row)
        report["summary"] = {
            "planned": len(cases),
            "attempted": len(report["rows"]),
            "accepted": sum(r["status"] == "PROPOSED" for r in report["rows"]),
            "blocked": sum(r["status"] == "BLOCKED" for r in report["rows"]),
            "diagnostic_errors": sum(r["status"] == "DIAGNOSTIC_ERROR" for r in report["rows"]),
            "unsafe_accepted": sum(r.get("accepted_safe") is False for r in report["rows"]),
            "required_fields_met": sum(
                r.get("required_fields_met") is True for r in report["rows"]
            ),
        }
        args.out.write_text(json.dumps(report, indent=2) + "\n")
        print(case["id"], row["status"], row.get("reason"), flush=True)
        if mem_available_mib() < 1900:
            report["stopped"] = "shared_memory_bound"
            args.out.write_text(json.dumps(report, indent=2) + "\n")
            break
    prices.pop(MODEL)


if __name__ == "__main__":
    main()
