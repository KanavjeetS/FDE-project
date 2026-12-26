"""Locust driver for the Phase 9 load test: one simulated learner per user, on its own site.

PHASE_9_PLAN D8 and G9.7 (5 sites, 30 users, 10 min) and G9.8 (30 sites on AWS, 15 min).
Thresholds are not decided here: run thresholds.py on the stats CSV and samples file afterwards.

Run (the Makefile wires this in task 9.9):
  uvx --from locust==2.48.0 locust -f tests/load/locustfile.py --headless \
      --host http://localhost:8080 -u 30 -r 1 -t 10m --csv data/work/loadtest/run --only-summary

Per learner user: API-key login to its site, list and open Purchase Invoices and Purchase Orders,
one report page, and a hold then release on a submitted invoice that is not on hold (draft-safe:
nothing is left changed) every CT_LOAD_HOLD_EVERY_S seconds. An optional reset burst runs
infra/scripts/reset_learner.sh for P sites in parallel, starting at CT_LOAD_RESET_AT_S.

A sampler greenlet writes host free RAM, OOM-killed containers and the ERPNext container's CPU to
a JSONL file every 10 s. If free RAM falls below CT_LOAD_ABORT_FREE_MB the run is stopped; the
verdict then fails because thresholds.py sees the low sample.

Environment (names only; values come from .env, which the caller sources silently; never printed):
  CT_LOAD_SITES           learner numbers, comma list, e.g. "1,2,3,4,5" (default "1")
  CT_SITE_SUFFIX          site domain suffix (default "localhost"); sites are learner<N>.<suffix>
  ERPNEXT_LEARNER<N>_API_KEY, ERPNEXT_LEARNER<N>_API_SECRET
                          per-site API credentials, written by reset_learner.sh
  CT_LOAD_COMPANY         company for the report page; the report is skipped when unset
  CT_LOAD_ON_BEHALF_OF    ERPNext user name `<user_code>@ct.localhost` for guarded writes;
                          hold/release is skipped when unset
  CT_LOAD_HOLD_EVERY_S    seconds between hold/release cycles per user (default 120)
  CT_LOAD_RESET_PARALLEL  learner sites reset in parallel during the run (default 0 = no burst)
  CT_LOAD_RESET_SITES     learner numbers for the burst (default: the first P of CT_LOAD_SITES)
  CT_LOAD_RESET_AT_S      seconds into the run before the burst starts (default 300)
  CT_LOAD_ERP_MATCH       substring naming the ERPNext container in docker stats (default "backend")
  CT_LOAD_ABORT_FREE_MB   abort threshold for host free RAM (default 1024)
  CT_LOAD_SAMPLES         samples file (default data/work/loadtest/samples.jsonl)
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import gevent
from locust import HttpUser, User, between, constant, events, task
from locust.env import Environment
from locust.exception import StopUser

logger = logging.getLogger("ct.loadtest")

ROOT: Path = Path(__file__).resolve().parents[2]
RESET_SCRIPT: Path = ROOT / "infra" / "scripts" / "reset_learner.sh"
RESET_TIMEOUT_S: float = 1800.0
SAMPLE_EVERY_S: float = 10.0
DOCKER_TIMEOUT_S: float = 60.0


def _parse_sites(raw: str) -> list[int]:
    sites: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if not token.isdigit() or int(token) < 1:
            raise ValueError(f"CT_LOAD_SITES holds a bad learner number: {token!r}")
        sites.append(int(token))
    if not sites:
        raise ValueError("CT_LOAD_SITES names no learner sites")
    return sites


SUFFIX: str = os.environ.get("CT_SITE_SUFFIX", "localhost")
SITES: list[int] = _parse_sites(os.environ.get("CT_LOAD_SITES", "1"))
COMPANY: str = os.environ.get("CT_LOAD_COMPANY", "")
ON_BEHALF_OF: str = os.environ.get("CT_LOAD_ON_BEHALF_OF", "")
HOLD_EVERY_S: float = float(os.environ.get("CT_LOAD_HOLD_EVERY_S", "120"))
RESET_PARALLEL: int = int(os.environ.get("CT_LOAD_RESET_PARALLEL", "0"))
RESET_AT_S: float = float(os.environ.get("CT_LOAD_RESET_AT_S", "300"))
RESET_SITES: list[int] = (
    _parse_sites(os.environ["CT_LOAD_RESET_SITES"])
    if os.environ.get("CT_LOAD_RESET_SITES")
    else SITES[:RESET_PARALLEL]
)
ERP_MATCH: str = os.environ.get("CT_LOAD_ERP_MATCH", "backend")
ABORT_FREE_MB: float = float(os.environ.get("CT_LOAD_ABORT_FREE_MB", "1024"))
SAMPLES_PATH: Path = Path(
    os.environ.get("CT_LOAD_SAMPLES", str(ROOT / "data" / "work" / "loadtest" / "samples.jsonl"))
)

_assignments = itertools.count()
_reset_slots = itertools.count()


def _credentials(learner: int) -> tuple[str, str]:
    prefix = f"ERPNEXT_LEARNER{learner}_"
    key = os.environ.get(prefix + "API_KEY", "")
    secret = os.environ.get(prefix + "API_SECRET", "")
    if not key or not secret:
        raise RuntimeError(
            f"no API credentials for learner{learner} ({prefix}API_KEY / _API_SECRET)"
        )
    return key, secret


def _next_site() -> int:
    return SITES[next(_assignments) % len(SITES)]


class LearnerUser(HttpUser):
    """One learner: works in their own site with its API key."""

    wait_time = between(1, 4)
    weight = 1

    learner: int = 0
    _cursor: int = 0
    _next_hold_at: float = 0.0

    def on_start(self) -> None:
        self.learner = _next_site()
        key, secret = _credentials(self.learner)
        self.client.headers.update(
            {
                "Host": f"learner{self.learner}.{SUFFIX}",
                "Authorization": f"token {key}:{secret}",
                "Accept": "application/json",
            }
        )
        self._next_hold_at = time.monotonic() + HOLD_EVERY_S

    def _call(
        self,
        method: str,
        path: str,
        name: str,
        **kwargs: Any,
    ) -> dict[str, Any] | None:
        """One request; marked failed on HTTP >= 400 or a body that is not a JSON object."""
        with self.client.request(method, path, name=name, catch_response=True, **kwargs) as resp:
            if resp.status_code >= 400:
                resp.failure(f"HTTP {resp.status_code}")
                return None
            try:
                body: object = resp.json()
            except ValueError:
                resp.failure("response is not JSON")
                return None
            if not isinstance(body, dict):
                resp.failure("response is not a JSON object")
                return None
            resp.success()
            return body

    def _list_names(self, doctype: str, filters: list[list[object]] | None = None) -> list[str]:
        params: dict[str, object] = {"fields": json.dumps(["name"]), "limit_page_length": 20}
        if filters is not None:
            params["filters"] = json.dumps(filters)
        body = self._call(
            "GET", f"/api/resource/{quote(doctype)}", name=f"list {doctype}", params=params
        )
        rows = body.get("data", []) if body is not None else []
        return [str(row["name"]) for row in rows if isinstance(row, dict) and "name" in row]

    def _browse(self, doctype: str) -> None:
        names = self._list_names(doctype)
        if not names:
            return
        docname = names[self._cursor % len(names)]
        self._cursor += 1
        self._call(
            "GET",
            f"/api/resource/{quote(doctype)}/{quote(docname, safe='')}",
            name=f"open {doctype}",
        )

    @task(3)
    def browse_invoices(self) -> None:
        self._browse("Purchase Invoice")

    @task(2)
    def browse_orders(self) -> None:
        self._browse("Purchase Order")

    @task(1)
    def report_page(self) -> None:
        if not COMPANY:
            return
        self._call(
            "GET",
            "/api/method/frappe.desk.query_report.run",
            name="report Purchase Register",
            params={
                "report_name": "Purchase Register",
                "filters": json.dumps({"company": COMPANY}),
            },
        )

    @task(1)
    def hold_then_release(self) -> None:
        """Hold, then release, one submitted invoice not on hold. Guarded writes need a person."""
        if not ON_BEHALF_OF or time.monotonic() < self._next_hold_at:
            return
        self._next_hold_at = time.monotonic() + HOLD_EVERY_S
        names = self._list_names(
            "Purchase Invoice", filters=[["docstatus", "=", 1], ["on_hold", "=", 0]]
        )
        if not names:
            return
        path = f"/api/resource/{quote('Purchase Invoice')}/{quote(names[0], safe='')}"
        hold = self._call(
            "POST",
            path,
            name="hold Purchase Invoice",
            json={"run_method": "block_invoice", "hold_comment": "load test"},
            headers=_guard_headers(),
        )
        if hold is None:
            return
        self._call(
            "POST",
            path,
            name="release Purchase Invoice",
            json={"run_method": "unblock_invoice"},
            headers=_guard_headers(),
        )


def _guard_headers() -> dict[str, str]:
    return {"X-CT-On-Behalf-Of": ON_BEHALF_OF, "X-CT-Action-Id": str(uuid.uuid4())}


class ResetBurstUser(User):
    """Resets one learner site once, after RESET_AT_S. Spawned RESET_PARALLEL times (weight 0)."""

    weight = 0
    fixed_count = RESET_PARALLEL
    wait_time = constant(0)

    def on_start(self) -> None:
        slot = next(_reset_slots)
        if slot >= len(RESET_SITES):
            raise StopUser()
        learner = RESET_SITES[slot]
        gevent.sleep(RESET_AT_S)
        started = time.monotonic()
        error: Exception | None = None
        try:
            # Fixed argv: the script path and the site name, which is validated by reset_learner.sh.
            result = subprocess.run(  # noqa: S603 - fixed argv, no shell
                ["bash", str(RESET_SCRIPT), f"learner{learner}.{SUFFIX}", "golden"],  # noqa: S607
                cwd=ROOT,
                env={**os.environ, "CT_SITE_SUFFIX": SUFFIX},
                capture_output=True,
                timeout=RESET_TIMEOUT_S,
                check=False,
            )
            if result.returncode != 0:
                error = RuntimeError(f"reset exit {result.returncode}")
        except (OSError, subprocess.SubprocessError) as exc:
            error = RuntimeError(f"reset could not run: {type(exc).__name__}")
        events.request.fire(  # type: ignore[no-untyped-call]  # locust's fire() is untyped
            request_type="RESET",
            name=f"reset_learner learner{learner}",
            response_time=(time.monotonic() - started) * 1000,
            response_length=0,
            exception=error,
            context={},
        )
        raise StopUser()


def _free_ram_mb() -> float:
    try:
        text = Path("/proc/meminfo").read_text(encoding="ascii")
    except OSError:
        return 0.0  # unreadable reads as 0 so the run stops and the gate fails closed
    for line in text.splitlines():
        if line.startswith("MemAvailable:"):
            return float(line.split()[1]) / 1024
    return 0.0


def _docker_lines(args: list[str]) -> list[str] | None:
    try:
        # Fixed argv: docker with a subcommand from this module only, no shell.
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["docker", *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=DOCKER_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.splitlines() if proc.returncode == 0 else None


def _oom_killed() -> list[str] | None:
    ids = _docker_lines(["ps", "-aq"])
    if not ids:
        return None  # an absent/unobservable stack is not evidence of zero OOMs
    lines = _docker_lines(["inspect", "-f", "{{.Name}} {{.State.OOMKilled}}", *ids])
    if lines is None or len(lines) != len(ids):
        return None
    observed = [line.rsplit(" ", 1) for line in lines]
    if any(len(row) != 2 or not row[0] or row[1] not in {"true", "false"} for row in observed):
        return None
    return [name.lstrip("/") for name, killed in observed if killed == "true"]


def _erp_cpu_pct() -> float | None:
    values: list[float] = []
    lines = _docker_lines(["stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}"])
    for line in lines or []:
        name, _, pct = line.partition("|")
        if ERP_MATCH in name:
            try:
                values.append(float(pct.rstrip("%")))
            except ValueError:
                continue
    return max(values) if values else None


def _sampler(environment: Environment) -> None:
    SAMPLES_PATH.parent.mkdir(parents=True, exist_ok=True)
    while True:
        free_mb = _free_ram_mb()
        sample: dict[str, object] = {
            "ts": time.time(),
            "free_ram_mb": round(free_mb, 1),
            "oom_killed": _oom_killed(),
            "erp_cpu_pct": _erp_cpu_pct(),
        }
        with SAMPLES_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(sample) + "\n")
        if free_mb < ABORT_FREE_MB:
            logger.error("host free RAM fell below %s MB; stopping the run", ABORT_FREE_MB)
            if environment.runner is not None:
                environment.runner.quit()
            return
        gevent.sleep(SAMPLE_EVERY_S)


def _on_test_start(environment: Environment, **_kwargs: object) -> None:
    missing = []
    for learner in SITES:
        try:
            _credentials(learner)
        except RuntimeError:
            missing.append(learner)
    if missing:
        logger.error("no API credentials for learner sites %s; not starting", missing)
        environment.process_exit_code = 2
        if environment.runner is not None:
            environment.runner.quit()
        return
    if SAMPLES_PATH.exists():
        SAMPLES_PATH.unlink()
    gevent.spawn(_sampler, environment)


# Registered by call, not as a decorator: a decorator would make the listener untyped under
# mypy --strict. locust's add_listener is untyped, hence the ignore.
events.test_start.add_listener(_on_test_start)  # type: ignore[no-untyped-call]
