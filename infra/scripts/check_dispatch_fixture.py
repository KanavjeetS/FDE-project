"""Run the isolated assistant decision proof: fresh local PG, no existing DSN, fake action sink."""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "fde_assistant_dispatch_test"


def main(receipt: Path) -> None:
    receipt = receipt.resolve()
    if receipt.exists():
        raise ValueError("a new proof requires a fresh JUnit filename")
    tools: dict[str, str] = {}
    for name in ("initdb", "pg_ctl", "createdb"):
        executable = shutil.which(name)
        if not executable:
            raise RuntimeError(f"install PostgreSQL before requesting this check: missing {name}")
        tools[name] = executable
    # No inherited DSN, role, proxy or provider keys. Keep only tool resolution and locale.
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C"}
    with tempfile.TemporaryDirectory(prefix="fde-dispatch-") as scratch:
        work = Path(scratch)
        data = work / "data"
        env["HOME"] = scratch
        password = secrets.token_hex(32)
        pwfile = work / "initpw"
        pwfile.touch(mode=0o600)
        pwfile.write_text(password + "\n", encoding="ascii")

        def run(argv: list[str], *, timeout: int = 60) -> None:
            subprocess.run(argv, check=True, cwd=ROOT, env=env, timeout=timeout)  # noqa: S603

        run(
            [
                tools["initdb"],
                "-D",
                str(data),
                "-U",
                "fixture",
                "--encoding=UTF8",
                "--no-locale",
                "--auth-local=reject",
                "--auth-host=scram-sha-256",
                f"--pwfile={pwfile}",
            ]
        )
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        nonce = secrets.token_hex(32)
        (data / "fde_dispatch_fixture_nonce").write_text(nonce + "\n", encoding="ascii")
        ctl = [tools["pg_ctl"], "-D", str(data), "-w", "-t", "25"]
        # A port collision fails startup; neither createdb nor pytest runs on a fallback.
        run(
            [
                *ctl,
                "-l",
                str(work / "server.log"),
                "start",
                "-o",
                f"-h 127.0.0.1 -p {port} -c unix_socket_directories='' "
                "-c dynamic_shared_memory_type=mmap",
            ]
        )
        try:
            env["PGPASSWORD"] = password
            run([tools["createdb"], "-h", "127.0.0.1", "-p", str(port), "-U", "fixture", NAME])
            env.update(
                {
                    "FDE_ASSISTANT_DISPATCH_TEST_DSN": (
                        f"host=127.0.0.1 port={port} user=fixture dbname={NAME} "
                        "sslmode=disable connect_timeout=5"
                    ),
                    "FDE_ASSISTANT_DISPATCH_TEST_PGDATA": str(data),
                    "FDE_ASSISTANT_DISPATCH_TEST_NONCE": nonce,
                    "PYTHONPATH": os.pathsep.join(
                        str(ROOT / member / "src")
                        for member in ("assistant", "actions", "knowledge", "dataplane")
                    ),
                }
            )
            run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "assistant/tests/test_assistant_dispatch_pg.py",
                    f"--junitxml={receipt}",
                ],
                timeout=120,
            )
            run(
                [
                    sys.executable,
                    "knowledge/tests/check_native_cache_receipt.py",
                    "junit",
                    str(receipt),
                    "dispatch",
                ]
            )
        finally:
            run([*ctl, "-m", "fast", "stop"])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
