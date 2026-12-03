"""Offline tests for fetch_datasets.py.

Runs under pytest (``py -3.12 -m pytest``) or directly
(``py -3.12 test_fetch_datasets.py``). No test touches the network: the HTTP
layer is injected as a fake transport, and temp folders come from tempfile.
"""

from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import traceback
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_datasets import (  # noqa: E402
    DATASETS,
    GLEIF_LATEST_URL,
    MANIFEST_NAME,
    DatasetSpec,
    ResolveError,
    RemoteFile,
    UnsafePathError,
    build_manifest_rows,
    extract_zip_safely,
    load_manifest,
    parse_gleif_latest,
    parse_zenodo_record,
    process_file,
    safe_member_target,
    safe_target,
    write_manifest,
    digest_file,
    check_expected,
    main,
)

BODY = b"the quick brown fox jumps over the lazy dog\n" * 64
NOW = "2026-12-02T00:00:00+00:00"


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def noop_sleep(_seconds: float) -> None:
    return None


class FakeResponse:
    """Minimal stand-in for an http.client response."""

    def __init__(self, body: bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = headers if headers is not None else {}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self._buf.close()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> bool:
        self.close()
        return False


def body_transport(body: bytes) -> Callable[[urllib.request.Request], FakeResponse]:
    def transport(_request: urllib.request.Request) -> FakeResponse:
        return FakeResponse(body, 200, {"Content-Length": str(len(body))})

    return transport


def never_transport(request: urllib.request.Request) -> FakeResponse:
    raise AssertionError(f"network must not be used, but was asked for {request.full_url}")


class RouterTransport:
    """Serves fixed JSON bodies by URL and records every request."""

    def __init__(self, routes: dict[str, bytes]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, request: urllib.request.Request) -> FakeResponse:
        self.calls.append(request.full_url)
        if request.full_url not in self.routes:
            raise AssertionError(f"unexpected network call: {request.full_url}")
        return FakeResponse(self.routes[request.full_url])


def expect_raises(exc_type: type[BaseException], fn: Callable[..., Any], *args: Any) -> None:
    try:
        fn(*args)
    except exc_type:
        return
    raise AssertionError(f"{fn.__name__}{args!r} did not raise {exc_type.__name__}")


def spec_by_name(name: str) -> DatasetSpec:
    return next(spec for spec in DATASETS if spec.name == name)


def demo_remote(md5: str | None, size: int | None, name: str = "a.bin") -> RemoteFile:
    return RemoteFile(
        dataset="demo",
        folder="demo",
        name=name,
        url="https://example.invalid/" + name,
        licence="CC BY 4.0",
        source_page="https://example.invalid/page",
        size=size,
        md5=md5,
    )


ZENODO_ENRON_FIXTURE: dict[str, Any] = {
    "id": 18334093,
    "files": [
        {
            "key": "enron_top_100000.zip",
            "size": 45_900_000,
            "checksum": "md5:0123456789abcdef0123456789abcdef",
            "links": {"self": "https://zenodo.org/api/records/18334093/files/enron_top_100000.zip/content"},
        },
        {
            "key": "enron_top_10000.zip",
            "size": 3_145_728,
            "checksum": "md5:dcd9c4badaa3e566d8a7c620a0915a98",
            "links": {"self": "https://zenodo.org/api/records/18334093/files/enron_top_10000.zip/content"},
        },
        {
            "key": "README.md",
            "size": 812,
            "checksum": "md5:ffffffffffffffffffffffffffffffff",
            "links": {"self": "https://zenodo.org/api/records/18334093/files/README.md/content"},
        },
    ],
}

GLEIF_FIXTURE: dict[str, Any] = {
    "data": {
        "publish_date": "2026-12-02T08:00:00Z",
        "lei2": {
            "full_file": {
                "csv": {
                    "url": "https://goldencopy.example.invalid/20261202-0800-gleif-goldencopy-lei2-golden-copy.csv.zip",
                    "size": 537_000_000,
                    "record_count": 3_513_659,
                }
            }
        },
        "rr": {
            "full_file": {
                "csv": {
                    "url": "https://goldencopy.example.invalid/20261202-0800-gleif-goldencopy-rr-golden-copy.csv.zip",
                    "size": 25_800_000,
                    "record_count": 494_413,
                }
            }
        },
        "repex": {
            "full_file": {
                "csv": {
                    "url": "https://goldencopy.example.invalid/20261202-0800-gleif-goldencopy-repex-golden-copy.csv.zip",
                    "size": 66_300_000,
                    "record_count": 6_518_579,
                }
            }
        },
    }
}


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def test_zipslip_guard_rejects_traversal_and_absolute_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for bad in ("../evil", "/etc/evil", "C:/evil", "C:\\evil", "sub/../../evil", "..\\evil"):
            expect_raises(UnsafePathError, safe_member_target, root, bad)
        inside = safe_member_target(root, "sub/ok.txt")
        assert inside.is_relative_to(root.resolve()), inside


def test_zip_extraction_rejects_escaping_member_and_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        archive = base / "bad.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../evil.txt", "owned")
        out_dir = base / "out"
        expect_raises(UnsafePathError, extract_zip_safely, archive, out_dir)
        assert not (base / "evil.txt").exists()
        assert not (out_dir / "evil.txt").exists()


def test_destination_guard_rejects_remote_name_outside_dest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        expect_raises(UnsafePathError, safe_target, root, "bpi2019", "../../x")
        expect_raises(UnsafePathError, safe_target, root, "bpi2019", "..")
        expect_raises(UnsafePathError, safe_target, root, "bpi2019", "sub/x.xes")
        ok = safe_target(root, "bpi2019", "BPI_Challenge_2019.xes")
        assert ok == root.resolve() / "bpi2019" / "BPI_Challenge_2019.xes", ok


# ---------------------------------------------------------------------------
# Verification and download behaviour (local files and fake transports)
# ---------------------------------------------------------------------------


def test_md5_mismatch_marks_corrupted_download_failed() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        expected = b"the bytes the publisher promised"
        rf = demo_remote(md5=md5_hex(expected), size=None)
        outcome = process_file(rf, dest, body_transport(b"corrupted bytes"), noop_sleep)
        assert outcome.status == "FAILED", outcome
        assert outcome.verified is False
        assert not (dest / "demo" / "a.bin").exists()
        assert not (dest / "demo" / "a.bin.part").exists(), "bad .part must be deleted"


def test_md5_check_flags_corrupted_local_file() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "local.bin"
        path.write_bytes(b"tampered")
        rf = demo_remote(md5=md5_hex(b"original"), size=None)
        reason = check_expected(rf, digest_file(path))
        assert reason is not None and "md5" in reason, reason


def test_existing_matching_file_is_skipped_without_network() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        (dest / "demo").mkdir()
        (dest / "demo" / "a.bin").write_bytes(BODY)
        rf = demo_remote(md5=md5_hex(BODY), size=len(BODY))
        outcome = process_file(rf, dest, never_transport, noop_sleep)
        assert outcome.status == "SKIP" and outcome.verified


def test_resume_with_range_appends_and_verifies() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        (dest / "demo").mkdir()
        (dest / "demo" / "a.bin.part").write_bytes(BODY[:100])
        seen: list[str | None] = []

        def ranged(request: urllib.request.Request) -> FakeResponse:
            seen.append(request.get_header("Range"))
            rest = BODY[100:]
            return FakeResponse(rest, 206, {"Content-Length": str(len(rest))})

        rf = demo_remote(md5=md5_hex(BODY), size=len(BODY))
        outcome = process_file(rf, dest, ranged, noop_sleep)
        assert outcome.status == "DOWNLOADED", outcome
        assert seen == ["bytes=100-"], seen
        assert (dest / "demo" / "a.bin").read_bytes() == BODY


def test_transient_429_is_retried_honouring_retry_after() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        calls = {"n": 0}
        sleeps: list[float] = []

        def flaky(request: urllib.request.Request) -> FakeResponse:
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 429, "Too Many Requests", {"Retry-After": "7"}, None
                )
            return FakeResponse(BODY, 200, {"Content-Length": str(len(BODY))})

        rf = demo_remote(md5=md5_hex(BODY), size=len(BODY))
        outcome = process_file(rf, dest, flaky, sleeps.append)
        assert outcome.status == "DOWNLOADED", outcome
        assert sleeps == [7.0], sleeps


# ---------------------------------------------------------------------------
# Publisher JSON parsing
# ---------------------------------------------------------------------------


def test_zenodo_parse_selects_only_enron_top_10000() -> None:
    files = parse_zenodo_record(ZENODO_ENRON_FIXTURE, spec_by_name("enron_ocel"))
    assert [f.name for f in files] == ["enron_top_10000.zip"], [f.name for f in files]
    only = files[0]
    assert only.folder == "enron_ocel"
    assert only.size == 3_145_728
    assert only.md5 == "dcd9c4badaa3e566d8a7c620a0915a98"
    assert only.url.endswith("/files/enron_top_10000.zip/content")
    assert only.gleif is False


def test_zenodo_parse_all_files_when_no_filter() -> None:
    spec = DatasetSpec(
        name="demo_all",
        folder="demo_all",
        licence="CC BY 4.0",
        source_page="https://zenodo.org/records/1",
        zenodo_record=1,
    )
    names = [f.name for f in parse_zenodo_record(ZENODO_ENRON_FIXTURE, spec)]
    assert names == ["README.md", "enron_top_10000.zip", "enron_top_100000.zip"], names


def test_zenodo_parse_fails_when_required_file_missing() -> None:
    payload = {"files": [ZENODO_ENRON_FIXTURE["files"][0]]}
    expect_raises(ResolveError, parse_zenodo_record, payload, spec_by_name("enron_ocel"))


def test_gleif_parse_extracts_url_size_publish_date_and_record_count() -> None:
    files = parse_gleif_latest(GLEIF_FIXTURE, spec_by_name("gleif"))
    assert [f.name for f in files] == [
        "20261202-0800-gleif-goldencopy-lei2-golden-copy.csv.zip",
        "20261202-0800-gleif-goldencopy-rr-golden-copy.csv.zip",
        "20261202-0800-gleif-goldencopy-repex-golden-copy.csv.zip",
    ], [f.name for f in files]
    lei2 = files[0]
    assert lei2.url.endswith("lei2-golden-copy.csv.zip")
    assert lei2.size == 537_000_000
    assert lei2.gleif_publish_date == "2026-12-02T08:00:00Z"
    assert lei2.record_count == 3_513_659
    assert lei2.md5 is None, "GLEIF publishes no checksum"
    assert lei2.gleif is True
    assert files[2].record_count == 6_518_579
    assert GLEIF_LATEST_URL.endswith("/publishes/latest")


# ---------------------------------------------------------------------------
# Manifest and CLI
# ---------------------------------------------------------------------------


def test_manifest_rebuild_is_identical_when_nothing_changed() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        rf = demo_remote(md5=md5_hex(BODY), size=len(BODY))
        first = process_file(rf, dest, body_transport(BODY), noop_sleep)
        assert first.status == "DOWNLOADED", first
        manifest = dest / MANIFEST_NAME
        write_manifest(manifest, build_manifest_rows([first], {}, [], NOW))
        bytes_first = manifest.read_bytes()

        previous = load_manifest(manifest)
        second = process_file(rf, dest, never_transport, noop_sleep)
        assert second.status == "SKIP", second
        write_manifest(
            manifest,
            build_manifest_rows([second], previous, [], "2030-01-01T00:00:00+00:00"),
        )
        bytes_second = manifest.read_bytes()
        assert bytes_first == bytes_second, (bytes_first, bytes_second)
        row = bytes_second.decode("utf-8").strip()
        assert first.downloaded_at is not None
        assert '"downloaded_at": "' + first.downloaded_at + '"' in row, (
            "skipped file must keep its original downloaded_at"
        )


def test_dry_run_resolves_gleif_without_downloading_or_writing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        import json

        router = RouterTransport({GLEIF_LATEST_URL: json.dumps(GLEIF_FIXTURE).encode("utf-8")})
        code = main(
            ["--dry-run", "--dest", tmp, "--only", "gleif", "bpi2019"],
            transport=router,
            sleep=noop_sleep,
        )
        assert code == 0, code
        assert router.calls == [GLEIF_LATEST_URL], router.calls
        assert not (Path(tmp) / MANIFEST_NAME).exists()


# ---------------------------------------------------------------------------
# Plain runner (used when pytest is not importable)
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    failures = 0
    names = sorted(n for n, obj in list(globals().items()) if n.startswith("test_") and callable(obj))
    for test_name in names:
        try:
            globals()[test_name]()
        except Exception:  # noqa: BLE001 - report and continue
            failures += 1
            print(f"FAIL {test_name}")
            traceback.print_exc()
        else:
            print(f"PASS {test_name}")
    print(f"\n{len(names) - failures} passed, {failures} failed")
    sys.exit(1 if failures else 0)
