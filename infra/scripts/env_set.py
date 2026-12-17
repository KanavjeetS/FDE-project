#!/usr/bin/env python3
"""Set names in a .env file from a JSON object on stdin (task 3.18, spec section 7.1).

Usage: printf '%s' '{"NAME": "value"}' | env_set.py [--file PATH] [--prefix PREFIX]

- Reads one JSON object {NAME: value}; every value is a string without a line break.
- `--prefix` is prepended to every name before validation.
- Every final name must match ^[A-Z][A-Z0-9_]*$. All names and values are validated before the file
  is touched, so a refused call writes nothing.
- Other lines (comments, blanks, other names) are kept as they are. An existing value is replaced;
  a new name is appended. A missing file is created with mode 0600.
- Prints only `set: NAME1 NAME2`. A value never reaches stdout, stderr or an exception message.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
DEFAULT_FILE = Path(__file__).resolve().parents[2] / ".env"


class EnvSetError(Exception):
    """Input refused; the message never contains a value."""


def parse_pairs(raw: str, prefix: str) -> list[tuple[str, str]]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EnvSetError("stdin must be a JSON object") from exc
    if not isinstance(payload, dict):
        raise EnvSetError("stdin must be a JSON object")
    pairs: list[tuple[str, str]] = []
    for name, value in payload.items():
        final = f"{prefix}{name}"
        if not NAME_RE.match(final):
            raise EnvSetError(f"name {final!r} must match ^[A-Z][A-Z0-9_]*$")
        if not isinstance(value, str):
            raise EnvSetError(f"value for {final} must be a string")
        if "\n" in value or "\r" in value:
            raise EnvSetError(f"value for {final} must not contain a line break")
        pairs.append((final, value))
    return pairs


def merge(existing: list[str], pairs: list[tuple[str, str]]) -> list[str]:
    lines = list(existing)
    for name, value in pairs:
        replacement = f"{name}={value}"
        hits = [
            i
            for i, line in enumerate(lines)
            if line.split("=", 1)[0].strip() == name and "=" in line
        ]
        if hits:
            for i in hits:
                lines[i] = replacement
        else:
            lines.append(replacement)
    return lines


def write_env(path: Path, pairs: list[tuple[str, str]]) -> None:
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    body = "\n".join(merge(existing, pairs)) + "\n"
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set names in a .env file from stdin JSON.")
    parser.add_argument(
        "--file", type=Path, default=DEFAULT_FILE, help="env file (default: repo .env)"
    )
    parser.add_argument("--prefix", default="", help="prepended to every name")
    args = parser.parse_args(argv)
    try:
        pairs = parse_pairs(sys.stdin.read(), args.prefix)
    except EnvSetError as exc:
        print(f"env_set: {exc}", file=sys.stderr)
        return 2
    write_env(args.file, pairs)
    print("set: " + " ".join(name for name, _ in pairs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
