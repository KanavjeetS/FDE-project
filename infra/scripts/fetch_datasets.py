#!/usr/bin/env python3
"""Fetch the REQUIRED P2P datasets into data/raw/ (list: docs/DATASETS.md).

Standard library only, so the same file runs under Windows (``py -3.12``)
and WSL Ubuntu (``python3``).

Usage:
    fetch_datasets.py [--dest DIR] [--only NAME ...] [--dry-run]

Exit code: 0 when every file is present and verified, 1 otherwise.
Dry-run resolves every file (only the small JSON APIs are called), prints a
plan table and downloads nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, TypeVar
from urllib.parse import urlparse

T = TypeVar("T")

USER_AGENT = "p2p-control-tower-fetch/1.0"
TIMEOUT_S = 60.0
MAX_RETRIES = 3
BACKOFF_BASE_S = 2.0
MAX_RETRY_AFTER_S = 300.0
MIB = 1024 * 1024
CHUNK = MIB
MANIFEST_NAME = "manifest.jsonl"
PART_SUFFIX = ".part"
ZENODO_API = "https://zenodo.org/api/records/{record_id}"
GLEIF_LATEST_URL = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest"
GLEIF_KINDS = ("lei2", "rr", "repex")
DEFAULT_DEST = Path(__file__).resolve().parents[2] / "data" / "raw"
MD5_RE = re.compile(r"[0-9a-f]{32}")
_FORBIDDEN_NAME_CHARS = ("/", "\\", ":", "\x00")

Transport = Callable[[urllib.request.Request], Any]
Sleep = Callable[[float], None]


class ResolveError(RuntimeError):
    """A publisher API response did not have the shape we expect."""


class UnsafePathError(ValueError):
    """A file name or archive member would land outside its folder."""


class VerificationFailed(RuntimeError):
    """A file did not match its expected size or MD5 (or GLEIF size)."""


class TransientError(ConnectionError):
    """A network condition worth retrying, such as a truncated body."""


@dataclass(frozen=True)
class StaticFile:
    name: str
    url: str
    md5: str


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    folder: str
    licence: str
    source_page: str
    static_files: tuple[StaticFile, ...] = ()
    zenodo_record: int | None = None
    zenodo_only: tuple[str, ...] | None = None
    gleif: bool = False
    extract_zip: str | None = None


@dataclass(frozen=True)
class RemoteFile:
    dataset: str
    folder: str
    name: str
    url: str
    licence: str
    source_page: str
    size: int | None
    md5: str | None
    gleif: bool = False
    gleif_publish_date: str | None = None
    record_count: int | None = None


@dataclass(frozen=True)
class Digest:
    size: int
    sha256: str
    md5: str


@dataclass(frozen=True)
class FileOutcome:
    file: RemoteFile
    status: str  # DOWNLOADED | SKIP | FAILED
    present: bool
    verified: bool
    digest: Digest | None
    downloaded_at: str | None
    message: str
    target: Path | None


@dataclass
class Resolved:
    spec: DatasetSpec
    files: list[RemoteFile] = field(default_factory=list)
    error: str | None = None


@dataclass
class DatasetResult:
    name: str
    files: list[FileOutcome] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.errors and not self.files:
            return "UNRESOLVED"
        if self.errors or any(not o.verified for o in self.files):
            return "FAILED"
        return "OK"


def _zenodo_page(record_id: int) -> str:
    return f"https://zenodo.org/records/{record_id}"


DATASETS: tuple[DatasetSpec, ...] = (
    DatasetSpec(
        name="bpi2019",
        folder="bpi2019",
        licence="CC BY 4.0",
        source_page="https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1",
        static_files=(
            StaticFile(
                name="BPI_Challenge_2019.xes",
                url="https://data.4tu.nl/file/35ed7122-966a-484e-a0e1-749b64e3366d/864493d1-3a58-47f6-ad6f-27f95f995828",
                md5="4eb909242351193a61e1c15b9c3cc814",
            ),
        ),
    ),
    DatasetSpec(
        name="bpi2019_ocel",
        folder="bpi2019_ocel",
        licence="CC BY 4.0",
        source_page="https://doi.org/10.4121/46a7e15b-10c7-4ab2-988d-ee67d8ea515a.v1",
        static_files=(
            StaticFile(
                name="BPIC19.zip",
                url="https://data.4tu.nl/file/46a7e15b-10c7-4ab2-988d-ee67d8ea515a/ae11f6ca-2824-407d-98ea-ec8bc456e714",
                md5="6890a7ff8d9af6b40c343489f39ddbbd",
            ),
            StaticFile(
                name="README.txt",
                url="https://data.4tu.nl/file/46a7e15b-10c7-4ab2-988d-ee67d8ea515a/a390c4a6-c0f0-4bbc-887d-82cd0756eec0",
                md5="dbeaee7d39351b9293b833cdc1d0d4b5",
            ),
        ),
        extract_zip="BPIC19.zip",
    ),
    DatasetSpec(
        name="ocel_sim",
        folder="ocel_sim",
        licence="CC BY 4.0",
        source_page=_zenodo_page(13879980),
        zenodo_record=13879980,
    ),
    DatasetSpec(
        name="ocel_collection",
        folder="ocel_collection",
        licence="CC BY 4.0",
        source_page=_zenodo_page(18333978),
        zenodo_record=18333978,
    ),
    DatasetSpec(
        name="ocel_p2p_park",
        folder="ocel_p2p_park",
        licence="CC BY 4.0",
        source_page=_zenodo_page(8412920),
        zenodo_record=8412920,
        zenodo_only=("ocel2-p2p.xml", "ocel2-p2p.sqlite"),
    ),
    DatasetSpec(
        name="enron_ocel",
        folder="enron_ocel",
        licence="CC BY 4.0",
        source_page=_zenodo_page(18334093),
        zenodo_record=18334093,
        zenodo_only=("enron_top_10000.zip",),
    ),
    DatasetSpec(
        name="gleif",
        folder="gleif",
        licence="CC0 1.0",
        source_page="https://goldencopy.gleif.org/",
        gleif=True,
    ),
)


# ---------------------------------------------------------------------------
# Names and paths
# ---------------------------------------------------------------------------


def validate_remote_name(name: str) -> str:
    """Reject names that are empty, dot-names, or carry path separators."""
    if not name or name in (".", "..") or any(ch in name for ch in _FORBIDDEN_NAME_CHARS):
        raise UnsafePathError(f"refusing file name {name!r}")
    return name


def safe_target(dest: Path, folder: str, name: str) -> Path:
    """Destination guard: the resolved target must stay inside dest."""
    validate_remote_name(folder)
    validate_remote_name(name)
    root = dest.resolve()
    target = (root / folder / name).resolve()
    if target == root or not target.is_relative_to(root):
        raise UnsafePathError(f"target {target} is outside {root}")
    return target


def safe_member_target(root: Path, member: str) -> Path:
    """Zip-slip guard: an archive member must resolve inside root."""
    normalised = member.replace("\\", "/")
    if (
        not normalised
        or normalised.startswith("/")
        or PurePosixPath(normalised).is_absolute()
        or PureWindowsPath(member).is_absolute()
        or PureWindowsPath(member).drive
    ):
        raise UnsafePathError(f"absolute archive member {member!r}")
    base = root.resolve()
    target = (base / normalised).resolve()
    if target == base or not target.is_relative_to(base):
        raise UnsafePathError(f"archive member escapes its folder: {member!r}")
    return target


def gleif_file_name(url: str) -> str:
    return validate_remote_name(PurePosixPath(urlparse(url).path).name)


# ---------------------------------------------------------------------------
# Publisher JSON parsing (pure, fixture-testable)
# ---------------------------------------------------------------------------


def _require_mapping(obj: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = obj.get(key)
    if not isinstance(value, Mapping):
        raise ResolveError(f"expected object {key!r}")
    return value


def _require_str(obj: Mapping[str, Any], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise ResolveError(f"expected non-empty string {key!r}")
    return value


def _require_int(obj: Mapping[str, Any], key: str) -> int:
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResolveError(f"expected non-negative integer {key!r}")
    return value


def parse_md5(value: object) -> str:
    """Parse a Zenodo-style 'md5:<hex>' checksum."""
    if not isinstance(value, str) or not value.startswith("md5:"):
        raise ResolveError(f"expected an md5 checksum, got {value!r}")
    digest = value[4:].strip().lower()
    if MD5_RE.fullmatch(digest) is None:
        raise ResolveError(f"malformed md5 checksum {value!r}")
    return digest


def parse_zenodo_record(payload: Mapping[str, Any], spec: DatasetSpec) -> list[RemoteFile]:
    """Select the files of a Zenodo record that the spec asks for."""
    entries = payload.get("files")
    if not isinstance(entries, list):
        raise ResolveError(f"Zenodo record {spec.zenodo_record} has no files list")
    by_key: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ResolveError("Zenodo file entry is not an object")
        by_key[_require_str(entry, "key")] = entry
    names = list(spec.zenodo_only) if spec.zenodo_only is not None else sorted(by_key)
    missing = [n for n in names if n not in by_key]
    if missing:
        raise ResolveError(f"Zenodo record {spec.zenodo_record} lacks {', '.join(missing)}")
    return [_zenodo_remote_file(spec, by_key[n]) for n in names]


def _zenodo_remote_file(spec: DatasetSpec, entry: Mapping[str, Any]) -> RemoteFile:
    links = _require_mapping(entry, "links")
    url = _require_str(links, "self")
    return RemoteFile(
        dataset=spec.name,
        folder=spec.folder,
        name=validate_remote_name(_require_str(entry, "key")),
        url=url,
        licence=spec.licence,
        source_page=spec.source_page,
        size=_require_int(entry, "size"),
        md5=parse_md5(entry.get("checksum")),
    )


def parse_gleif_latest(payload: Mapping[str, Any], spec: DatasetSpec) -> list[RemoteFile]:
    """Extract the three Golden Copy CSV zips from the 'publishes/latest' JSON."""
    data = _require_mapping(payload, "data")
    publish_date = _require_str(data, "publish_date")
    files: list[RemoteFile] = []
    for kind in GLEIF_KINDS:
        section = _require_mapping(data, kind)
        full_file = _require_mapping(section, "full_file")
        csv = _require_mapping(full_file, "csv")
        url = _require_str(csv, "url")
        count = csv.get("record_count", full_file.get("record_count"))
        record_count = count if isinstance(count, int) and not isinstance(count, bool) else None
        files.append(
            RemoteFile(
                dataset=spec.name,
                folder=spec.folder,
                name=gleif_file_name(url),
                url=url,
                licence=spec.licence,
                source_page=spec.source_page,
                size=_require_int(csv, "size"),
                md5=None,
                gleif=True,
                gleif_publish_date=publish_date,
                record_count=record_count,
            )
        )
    names = [f.name for f in files]
    if len(set(names)) != len(names):
        raise ResolveError(f"GLEIF file names collide: {names}")
    return files


def resolve_dataset(spec: DatasetSpec, get_json: Callable[[str], Any]) -> list[RemoteFile]:
    """Resolve a dataset to concrete files. Only Zenodo and GLEIF call the network."""
    if spec.zenodo_record is not None:
        payload = get_json(ZENODO_API.format(record_id=spec.zenodo_record))
        return parse_zenodo_record(_as_mapping(payload), spec)
    if spec.gleif:
        return parse_gleif_latest(_as_mapping(get_json(GLEIF_LATEST_URL)), spec)
    return [
        RemoteFile(
            dataset=spec.name,
            folder=spec.folder,
            name=f.name,
            url=f.url,
            licence=spec.licence,
            source_page=spec.source_page,
            size=None,
            md5=f.md5,
        )
        for f in spec.static_files
    ]


def _as_mapping(payload: Any) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise ResolveError("API response is not a JSON object")
    return payload


# ---------------------------------------------------------------------------
# HTTP with retries
# ---------------------------------------------------------------------------


def default_transport(request: urllib.request.Request) -> Any:
    return urllib.request.urlopen(request, timeout=TIMEOUT_S)


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(
        exc,
        (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException),
    )


def _retry_after_seconds(exc: urllib.error.HTTPError) -> float | None:
    headers = exc.headers
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return None
    try:
        return max(0.0, float(str(raw).strip()))
    except ValueError:
        return None


def retry_delay(exc: BaseException, attempt: int) -> float:
    if isinstance(exc, urllib.error.HTTPError):
        advised = _retry_after_seconds(exc)
        if advised is not None:
            return min(advised, MAX_RETRY_AFTER_S)
    return BACKOFF_BASE_S * (2**attempt)


def describe(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} {exc.reason}"
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def run_with_retries(
    action: Callable[[], T],
    *,
    label: str,
    sleep: Sleep,
    retries: int = MAX_RETRIES,
) -> T:
    """Run action, retrying transient failures with exponential backoff."""
    attempt = 0
    while True:
        try:
            return action()
        except Exception as exc:
            if attempt >= retries or not is_transient(exc):
                raise
            delay = retry_delay(exc, attempt)
            print(
                f"  {label}: transient error ({describe(exc)}); "
                f"retry {attempt + 1}/{retries} in {delay:.0f}s",
                flush=True,
            )
            sleep(delay)
            attempt += 1


def fetch_json(url: str, transport: Transport, sleep: Sleep) -> Any:
    def action() -> Any:
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        with transport(request) as response:
            body = response.read()
        return json.loads(body.decode("utf-8"))

    return run_with_retries(action, label=url, sleep=sleep)


# ---------------------------------------------------------------------------
# Hashing and verification
# ---------------------------------------------------------------------------


class Hashers:
    """SHA-256 and MD5 computed in one pass over the bytes."""

    def __init__(self) -> None:
        self._sha = hashlib.sha256()
        self._md5 = hashlib.md5(usedforsecurity=False)
        self._size = 0

    def update(self, block: bytes) -> None:
        self._sha.update(block)
        self._md5.update(block)
        self._size += len(block)

    def feed_file(self, path: Path, nbytes: int) -> None:
        remaining = nbytes
        with path.open("rb") as handle:
            while remaining > 0:
                block = handle.read(min(CHUNK, remaining))
                if not block:
                    raise OSError(f"{path} is shorter than {nbytes} bytes")
                self.update(block)
                remaining -= len(block)

    def digest(self) -> Digest:
        return Digest(size=self._size, sha256=self._sha.hexdigest(), md5=self._md5.hexdigest())


def digest_file(path: Path) -> Digest:
    hashers = Hashers()
    hashers.feed_file(path, path.stat().st_size)
    return hashers.digest()


def check_expected(rf: RemoteFile, digest: Digest) -> str | None:
    """Return None when the digest matches what the publisher gave us."""
    if rf.size is None and rf.md5 is None:
        return "no expected size or checksum to verify against"
    if rf.size is not None and digest.size != rf.size:
        return f"size {digest.size} bytes, expected {rf.size}"
    if rf.md5 is not None and digest.md5 != rf.md5:
        return f"md5 {digest.md5}, expected {rf.md5}"
    return None


def expected_desc(rf: RemoteFile) -> str:
    if rf.size is not None and rf.md5 is not None:
        return "size and md5"
    if rf.size is not None:
        return "size"
    return "md5"


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


class Progress:
    """Prints at most one line per 10% (or per 256 MiB when size is unknown)."""

    def __init__(self, label: str, total: int | None) -> None:
        self._label = label
        self._total = total
        self._next_pct = 10
        self._next_mark = 256 * MIB

    def update(self, done: int) -> None:
        if self._total:
            pct = min(100, done * 100 // self._total)
            if pct >= self._next_pct:
                shown = (pct // 10) * 10
                print(
                    f"  {self._label}: {shown}% ({fmt_size(done)} of {fmt_size(self._total)})",
                    flush=True,
                )
                self._next_pct = shown + 10
        elif done >= self._next_mark:
            print(f"  {self._label}: {fmt_size(done)} received", flush=True)
            self._next_mark = (done // (256 * MIB) + 1) * 256 * MIB


def _content_length(response: Any) -> int | None:
    headers = getattr(response, "headers", None)
    raw = headers.get("Content-Length") if headers is not None else None
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _finalise(rf: RemoteFile, part: Path, target: Path, hashers: Hashers) -> Digest:
    digest = hashers.digest()
    reason = check_expected(rf, digest)
    if reason is not None:
        part.unlink(missing_ok=True)
        raise VerificationFailed(reason)
    os.replace(part, target)
    return digest


def _download_once(
    rf: RemoteFile,
    target: Path,
    part: Path,
    transport: Transport,
    progress: Progress,
) -> Digest:
    """One attempt. Resumes from the .part file when the server honours Range."""
    offset = part.stat().st_size if part.is_file() else 0
    if rf.size is not None and offset > rf.size:
        part.unlink()
        offset = 0
    if offset and rf.size is not None and offset == rf.size:
        hashers = Hashers()
        hashers.feed_file(part, offset)
        return _finalise(rf, part, target, hashers)

    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(rf.url, headers=headers)
    try:
        response = transport(request)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and offset:
            part.unlink(missing_ok=True)
            raise TransientError("range not satisfiable; restarting download") from exc
        raise

    hashers = Hashers()
    with response as resp:
        status = getattr(resp, "status", None) or 200
        if offset and status == 206:
            hashers.feed_file(part, offset)
            mode = "ab"
        else:
            offset = 0
            mode = "wb"
        expected_body = _content_length(resp)
        written = 0
        progress.update(offset)
        with part.open(mode) as out:
            while True:
                block = resp.read(CHUNK)
                if not block:
                    break
                out.write(block)
                hashers.update(block)
                written += len(block)
                progress.update(offset + written)
    if expected_body is not None and written < expected_body:
        raise TransientError(f"connection closed after {written} of {expected_body} bytes")
    return _finalise(rf, part, target, hashers)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def process_file(
    rf: RemoteFile,
    dest: Path,
    transport: Transport,
    sleep: Sleep,
) -> FileOutcome:
    target = safe_target(dest, rf.folder, rf.name)
    part = target.with_name(target.name + PART_SUFFIX)
    existing: Digest | None = None
    if target.is_file():
        existing = digest_file(target)
        reason = check_expected(rf, existing)
        if reason is None:
            print(
                f"[{rf.dataset}] {rf.name}: SKIP (present, {expected_desc(rf)} match)",
                flush=True,
            )
            return FileOutcome(rf, "SKIP", True, True, existing, None, "", target)
        print(
            f"[{rf.dataset}] {rf.name}: on disk but does not match ({reason}); re-downloading",
            flush=True,
        )
    print(
        f"[{rf.dataset}] {rf.name}: START expected {fmt_size(rf.size)} from {rf.url}",
        flush=True,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    progress = Progress(f"[{rf.dataset}] {rf.name}", rf.size)
    try:
        digest = run_with_retries(
            lambda: _download_once(rf, target, part, transport, progress),
            label=rf.name,
            sleep=sleep,
        )
    except Exception as exc:
        message = describe(exc)
        print(f"[{rf.dataset}] {rf.name}: FAILED ({message})", flush=True)
        present = target.is_file()
        return FileOutcome(
            rf, "FAILED", present, False, existing if present else None, None, message, target
        )
    print(
        f"[{rf.dataset}] {rf.name}: DONE md5 {digest.md5} sha256 {digest.sha256}",
        flush=True,
    )
    return FileOutcome(rf, "DOWNLOADED", True, True, digest, utc_now_iso(), "", target)


# ---------------------------------------------------------------------------
# Zip extraction (zip-slip safe, run once per verified archive)
# ---------------------------------------------------------------------------


def extract_zip_safely(zip_path: Path, out_dir: Path) -> int:
    base = out_dir.resolve()
    base.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        plan = [(info, safe_member_target(base, info.filename)) for info in archive.infolist()]
        for info, target in plan:
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".extracting")
            with archive.open(info) as src, tmp.open("wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)
            os.replace(tmp, target)
    return len(plan)


def extract_once(zip_path: Path, out_dir: Path, md5: str) -> str:
    marker = out_dir / f".extracted-{md5}"
    if marker.exists():
        return f"extraction skipped ({marker.name} present)"
    count = extract_zip_safely(zip_path, out_dir)
    marker.write_text(f"{count} members\n", encoding="utf-8")
    return f"extracted {count} members"


def _maybe_extract(spec: DatasetSpec, result: DatasetResult, dest: Path) -> list[str]:
    zip_outcome = next((o for o in result.files if o.file.name == spec.extract_zip), None)
    if zip_outcome is None or not zip_outcome.verified or zip_outcome.target is None:
        return []  # the download failure is already reported
    if zip_outcome.file.md5 is None:
        return [f"cannot extract {zip_outcome.file.name}: no MD5 to key the marker"]
    try:
        message = extract_once(zip_outcome.target, dest / spec.folder, zip_outcome.file.md5)
    except Exception as exc:
        print(f"[{spec.name}] extraction FAILED ({describe(exc)})", flush=True)
        return [f"extraction failed: {describe(exc)}"]
    print(f"[{spec.name}] {message}", flush=True)
    return []


def run_dataset(item: Resolved, dest: Path, transport: Transport, sleep: Sleep) -> DatasetResult:
    result = DatasetResult(name=item.spec.name)
    if item.error is not None:
        result.errors.append(item.error)
        return result
    for rf in item.files:
        try:
            outcome = process_file(rf, dest, transport, sleep)
        except Exception as exc:  # one bad file must not abort the rest
            message = describe(exc)
            print(f"[{rf.dataset}] {rf.name}: FAILED ({message})", flush=True)
            outcome = FileOutcome(rf, "FAILED", False, False, None, None, message, None)
        result.files.append(outcome)
    if item.spec.extract_zip:
        result.errors.extend(_maybe_extract(item.spec, result, dest))
    return result


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def load_manifest(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    if not path.is_file():
        return rows
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            print(f"  warning: manifest line {line_no} is not JSON; ignored", flush=True)
            continue
        if isinstance(row, dict) and "dataset" in row and "file" in row:
            rows[(str(row["dataset"]), str(row["file"]))] = row
    return rows


def _row_for(outcome: FileOutcome, previous: Mapping[str, Any], now_iso: str) -> dict[str, Any]:
    rf = outcome.file
    if outcome.status == "DOWNLOADED":
        downloaded_at = outcome.downloaded_at or now_iso
    else:
        downloaded_at = previous.get("downloaded_at") or now_iso
    assert outcome.digest is not None
    return {
        "dataset": rf.dataset,
        "file": rf.name,
        "relative_path": f"{rf.folder}/{rf.name}",
        "source_url": rf.url,
        "source_page": rf.source_page,
        "licence": rf.licence,
        "size_bytes": outcome.digest.size,
        "md5": outcome.digest.md5,
        "md5_expected": rf.md5,
        "sha256": outcome.digest.sha256,
        "verified": outcome.verified,
        "gleif_publish_date": rf.gleif_publish_date,
        "record_count": rf.record_count,
        "downloaded_at": downloaded_at,
    }


def build_manifest_rows(
    outcomes: Sequence[FileOutcome],
    previous: Mapping[tuple[str, str], Mapping[str, Any]],
    carried: Sequence[Mapping[str, Any]],
    now_iso: str,
) -> list[dict[str, Any]]:
    """Pure: the same inputs always give the same rows, sorted by (dataset, file)."""
    rows: list[dict[str, Any]] = []
    for outcome in outcomes:
        if not outcome.present or outcome.digest is None:
            continue
        key = (outcome.file.dataset, outcome.file.name)
        rows.append(_row_for(outcome, previous.get(key, {}), now_iso))
    rows.extend(dict(row) for row in carried)
    rows.sort(key=lambda r: (r["dataset"], r["file"]))
    return rows


def write_manifest(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=True) + "\n")
    os.replace(tmp, path)


def _carried_rows(
    previous: Mapping[tuple[str, str], Mapping[str, Any]],
    processed: set[tuple[str, str]],
    dest: Path,
) -> list[dict[str, Any]]:
    """Keep manifest rows for files not touched by this run, if they still exist."""
    carried: list[dict[str, Any]] = []
    for key, row in previous.items():
        if key in processed:
            continue
        try:
            parts = PurePosixPath(str(row["relative_path"])).parts
            if len(parts) != 2:
                continue
            target = safe_target(dest, parts[0], parts[1])
        except (KeyError, UnsafePathError):
            continue
        if target.is_file():
            carried.append(dict(row))
    return carried


# ---------------------------------------------------------------------------
# Dry run and summary
# ---------------------------------------------------------------------------


def fmt_size(num_bytes: int | None) -> str:
    if num_bytes is None:
        return "unknown"
    return f"{num_bytes / MIB:,.1f} MiB"


def render_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def line(cells: Sequence[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    lines = [line(headers), line(["-" * w for w in widths])]
    lines.extend(line(row) for row in rows)
    return "\n".join(lines)


def checksum_text(rf: RemoteFile) -> str:
    if rf.md5 is not None and rf.size is not None:
        return f"md5 {rf.md5}"
    if rf.md5 is not None:
        return f"md5 {rf.md5} (size not pinned)"
    return "size only (sha256 at download)"


def plan_state(rf: RemoteFile, dest: Path) -> tuple[str, str]:
    try:
        target = safe_target(dest, rf.folder, rf.name)
    except UnsafePathError as exc:
        return "UNSAFE", str(exc)
    if not target.is_file():
        return "missing", str(target)
    if rf.size is not None and target.stat().st_size != rf.size:
        return "on disk, size differs", str(target)
    return "on disk", str(target)


def print_plan(resolved: Sequence[Resolved], dest: Path) -> bool:
    ok = True
    rows: list[list[str]] = []
    details: list[str] = []
    for item in resolved:
        if item.error is not None:
            ok = False
            rows.append([item.spec.name, "-", "-", "-", "UNRESOLVED"])
            details.append(f"{item.spec.name}: {item.error}")
            continue
        for rf in item.files:
            state, target_text = plan_state(rf, dest)
            if state == "UNSAFE":
                ok = False
            rows.append([rf.dataset, rf.name, fmt_size(rf.size), checksum_text(rf), state])
            extra = ""
            if rf.gleif:
                extra = f"\n    publish: {rf.gleif_publish_date}, records: {rf.record_count}"
            details.append(
                f"{rf.dataset}/{rf.name}\n"
                f"    target:  {target_text}\n"
                f"    url:     {rf.url}\n"
                f"    source:  {rf.source_page} ({rf.licence}){extra}"
            )
    print()
    print(render_table(["DATASET", "FILE", "SIZE", "CHECKSUM", "STATE"], rows))
    print("\nSizes shown as 'unknown' are not published with the file; their MD5 is the check.")
    print("\nDetails:")
    for block in details:
        print("  " + block.replace("\n", "\n  "))
    return ok


def print_summary(results: Sequence[DatasetResult]) -> None:
    rows: list[list[str]] = []
    for result in results:
        present = [o for o in result.files if o.present and o.target is not None]
        total_bytes = sum(o.target.stat().st_size for o in present if o.target and o.target.is_file())
        rows.append(
            [
                result.name,
                f"{len(present)}/{len(result.files)}",
                f"{total_bytes / MIB:,.1f}",
                result.status,
            ]
        )
    print("\nSUMMARY")
    print(render_table(["DATASET", "FILES", "TOTAL MiB", "STATUS"], rows))
    for result in results:
        for error in result.errors:
            print(f"  {result.name}: {error}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch the required P2P datasets (docs/DATASETS.md) into data/raw/."
    )
    parser.add_argument(
        "--dest",
        default=str(DEFAULT_DEST),
        help=f"destination folder (default: {DEFAULT_DEST})",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        choices=[spec.name for spec in DATASETS],
        metavar="NAME",
        help="limit the run to these datasets",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="resolve every file and print the plan; download nothing",
    )
    return parser.parse_args(argv)


def select_datasets(only: Sequence[str] | None) -> list[DatasetSpec]:
    if not only:
        return list(DATASETS)
    wanted = set(only)
    return [spec for spec in DATASETS if spec.name in wanted]


def resolve_all(
    specs: Sequence[DatasetSpec], transport: Transport, sleep: Sleep
) -> list[Resolved]:
    def get_json(url: str) -> Any:
        return fetch_json(url, transport, sleep)

    resolved: list[Resolved] = []
    for spec in specs:
        print(f"Resolving {spec.name} ...", flush=True)
        try:
            files = resolve_dataset(spec, get_json)
        except Exception as exc:
            message = describe(exc)
            print(f"  RESOLVE FAILED: {message}", flush=True)
            resolved.append(Resolved(spec=spec, error=message))
            continue
        print(f"  {len(files)} file(s)", flush=True)
        resolved.append(Resolved(spec=spec, files=files))
    return resolved


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: Transport | None = None,
    sleep: Sleep = time.sleep,
) -> int:
    args = parse_args(argv)
    tp: Transport = transport if transport is not None else default_transport
    dest = Path(args.dest).expanduser().resolve()
    specs = select_datasets(args.only)
    mode = "DRY RUN (no data files downloaded)" if args.dry_run else "DOWNLOAD"
    print(f"fetch_datasets: {mode}; destination {dest}", flush=True)

    resolved = resolve_all(specs, tp, sleep)
    if args.dry_run:
        return 0 if print_plan(resolved, dest) else 1

    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / MANIFEST_NAME
    previous = load_manifest(manifest_path)
    results: list[DatasetResult] = []
    for item in resolved:
        print(f"\n== {item.spec.name} ({item.spec.licence}) ==", flush=True)
        results.append(run_dataset(item, dest, tp, sleep))

    outcomes = [o for r in results for o in r.files]
    processed = {(o.file.dataset, o.file.name) for o in outcomes}
    rows = build_manifest_rows(
        outcomes, previous, _carried_rows(previous, processed, dest), utc_now_iso()
    )
    write_manifest(manifest_path, rows)
    print(f"\nManifest: {manifest_path} ({len(rows)} rows)")
    print_summary(results)
    return 0 if all(r.status == "OK" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
