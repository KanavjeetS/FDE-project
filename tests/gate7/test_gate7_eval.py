"""The offline evaluation and the no-credential refusal (PHASE_7_PLAN G7.2 and section 3, D3).

`make eval-offline` replays the FAKE recording through the real orchestrator and the real judge,
with no network and no secret. The run here is the same call, with its outputs kept under the
test's own directory. The no-credential check runs the live entry point with no model key and no
AWS setup, and fails if a socket is opened: the refusal must come before any call.
"""

from __future__ import annotations

import json
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ct_assistant.evals.runner import Paths, default_paths, main


def _paths(tmp_path: Path, **overrides: Path) -> Paths:
    return replace(
        default_paths(),
        work_root=tmp_path / "eval",
        runs_dir=tmp_path / "runs",
        **overrides,
    )


def test_the_offline_evaluation_is_green_and_labelled_as_fake(tmp_path: Path) -> None:
    code = main(["--mode", "replay"], environ={}, paths=_paths(tmp_path))
    assert code == 0, "the replay harness is green"
    (run_dir,) = sorted((tmp_path / "eval").glob("eval-replay-*"))
    summary: dict[str, Any] = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["harness_green"] is True
    assert summary["mode"] == "replay"
    # The recording is scripted: its numbers are not model results, and the summary says so.
    assert str(summary["source"]).startswith("FAKE RECORDINGS")
    assert (run_dir / "outputs.jsonl").read_text(encoding="utf-8").strip() != ""


def test_the_live_run_with_no_credential_is_refused_before_any_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_socket(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a network connection was attempted before the refusal")

    monkeypatch.setattr(socket.socket, "connect", no_socket)
    # No ANTHROPIC_API_KEY and no AWS region, profile or credentials: nothing can be selected.
    # The input files are absent too, so the refusal must come before any of them is read.
    paths = _paths(
        tmp_path,
        blind=tmp_path / "absent" / "blind_cases.json",
        adversarial=tmp_path / "absent" / "cases",
    )
    code = main(["--mode", "live"], environ={"PG_HOST": "localhost"}, paths=paths)
    err = capsys.readouterr().err
    assert code == 2
    assert "no model credential" in err
    assert "No such file" not in err
    assert not (tmp_path / "eval").exists(), "nothing was written"


def test_an_explicit_anthropic_provider_without_its_key_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_socket(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a network connection was attempted before the refusal")

    monkeypatch.setattr(socket.socket, "connect", no_socket)
    code = main(
        ["--mode", "live"],
        environ={"CT_ASSISTANT_PROVIDER": "anthropic"},
        paths=_paths(tmp_path),
    )
    assert code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
