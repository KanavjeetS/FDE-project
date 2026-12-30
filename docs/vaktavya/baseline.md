# M1 · Public baseline protocol v1

Comparison only. No feature work, migration, deployment or private oracle. The qualification target is a reproducible observation of two specific revisions, including failures. No outcome here authorizes advancement, establishes an independent holdout or grants VE points.

## Before measurement

- Main a56110c77807caffacc600a1a2f30357447621af and PR 3 dcb69a896d13daa39171d2e6bcd9e6923a63e17c must be present in the local Git object store. Ref names are never execution inputs.
- Use Python 3.12 and openpyxl 3.1.5. Export clean snapshots twice. Use one pinned draft verdict driver with each revision's own threshold evaluator. Record timings separately and compare deterministic receipts including returned verdict codes. Record source-tree and lockfile identities.
- Run all 65 public reference vectors, nine controlled R1/R2 probes, three routing questions, the collision triplet, the three hash-pinned permitted workbook placements and all offline acquisition tests. The two identical workbooks are one content family. No file enumeration in the handoff directory. Do not load answer manifests.
- Preserve the original Phase 1 evidence. Expect 14 offline checks, 65 matching rule vectors, 3/8 and 8/8 matching telemetry controls and raw exit codes 1 and 0 for main and draft respectively. Record the known over-order result, route differences and first-sheet-only behavior. Missing inputs or changed signatures must fail the reproduction check. The expected discrepancies are not product passes.
- Public E02 exercises must distinguish correct, empty, malformed, wrong evidence and unauthorized outputs and prevent a positive judge from overriding any deterministic error. Public examples remain permanently ineligible for blind use.
- Freeze the candidate-independent public protocol separately from any E01 commitment. A separate custodian must sign the private corpus, family partition, oracle, evaluation tools and denial cases, control runtime access and disclose only a public commitment. Stop before feature work pending that boundary. No model, API keys or real transactions.

## Local replay

Run from a complete Git clone on Linux with Python 3.12, openpyxl 3.1.5 and jsonschema 4.26.0. The public control unit tests use only the standard library. Supply an extracted, integrity-checked v2 fixture directory. Do not mount private evaluation files. Keep output outside Git. Choose a fresh destination every time.

~~~bash
python -IB -m unittest discover -s tests/vaktavya -v
python -B tests/vaktavya/replay.py ../spec/04_synthetic_data/fixtures ../run-01
python -B tests/vaktavya/check_receipts.py ../run-01
~~~

The runner uses clean Git archives without submodule initialization, a temporary home, explicit probe paths and three byte-verified copies of source workbooks. It executes trusted pinned project code. This is process isolation on one host. Use network containment at the host boundary for assurance. No service ports or IdP are required.

The independent public observations established one canonical SHA-256 fingerprint per deterministic payload. Fingerprints detect regressions in vector identity, type, verdict, case order, lock and tree provenance. The checker also validates tool hashes, fixture identities, run indices, envelope structure and eleven deliberate corruptions per run. A digest cannot prove the identity of a signer or that a test actually ran. Never use these fingerprints in product logic, retrieval or blind evaluation. Preserve incomplete runs. Compare revised products against these historical witnesses separately, never replace the controls to fit a new candidate.

## Registered controls

CI and Compose use one entry point, run_public.py. The standalone workflow is manual or reusable. The existing PR workflow runs the same entry point using its existing locked Python environment. Neither path uses private evaluation inputs, live credentials, an application server or external business services.

The earlier discovery command runs only the 13 top-level tests. The runner launches those 13 and the nested 39 separately. The previously reviewed test names are frozen in tests/vaktavya/public-tests.json. Their SHA-256 and the original public gold.schema.json digest are pinned in the runner. The schema is the unmodified 05_quality_security/eval/gold.schema.json from the v2 handoff. It declares fields and types and contains no examples, source material, labels or expected answers. The schema filename does not denote a test set.

A strict run requires CPython 3.12 on Linux and installed versions matching the vaktavya-controls group. The group selects nine already locked distributions. No package pins or wheel hashes were changed. Use a clean disposable checkout. UV_PROJECT_ENVIRONMENT points to a dedicated location because uv sync can remove unrelated packages from the chosen environment.

~~~bash
export UV_PROJECT_ENVIRONMENT="$PWD/.venv-m1-public"
uv lock --check --offline --no-python-downloads
uv sync --locked --only-group vaktavya-controls --no-build --no-python-downloads
"$UV_PROJECT_ENVIRONMENT/bin/python" -IB tests/vaktavya/run_public.py
~~~

Use --offline on the sync command if the approved wheel cache is already available. Without that option uv may contact the configured package registry. A zero exit with status public_controls_passed covers the public suite only. A dependency mismatch, changed inventory, missing suite, import error, renamed or duplicated test, skip, expected failure, failed assertion, unexpected success, timeout or missing result prevents that outcome. The runner discards child output and reports aggregate counters and missing test identities from the approved inventory. The diagnostic command below is for hosts with different installed versions. Its diagnostic_only status cannot qualify the locked build. CI and Compose never pass that flag.

~~~bash
python -IB tests/vaktavya/run_public.py --host-diagnostic
~~~

When coverage changes, preserve the 52 current identities unless there is a reviewed retirement record. The independent reviewer should compare the names, test content and proposed inventory against the accepted revision before changing any fingerprint. A matching list cannot prove that assertions are sufficiently strong. Reviewers retain responsibility for that judgment.

## Disposable container

The previous standard-library-only container cannot run the new dependency-backed tests. VE_PYTHON_DIGEST now identifies the Python 3.12 base for building an image, while VE_CONTROLS_IMAGE identifies the prepared local image for execution. A stock interpreter without the nine dependencies will fail. Use only an approved local Linux base image, approved hash-matching wheels and an empty build context outside the repository. The commands below assume an authorized Docker host with all inputs already available. They do not authorize provisioning, a remote pull or publication.

~~~bash
set -eu
: "${VE_PYTHON_DIGEST:?approved local sha256 digest required}"
: "${VE_WHEELHOUSE:?local approved wheel directory required}"
docker image inspect "python@$VE_PYTHON_DIGEST" >/dev/null
stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT
uv export --only-group vaktavya-controls --locked --offline --no-header --no-annotate > "$stage/requirements.txt"
python -Im pip download --disable-pip-version-check --no-index --find-links="$VE_WHEELHOUSE" --require-hashes --only-binary=:all: -r "$stage/requirements.txt" --dest "$stage/wheels"
docker build --network=none --pull=false --build-arg "VE_PYTHON_DIGEST=$VE_PYTHON_DIGEST" -f infra/Dockerfile.vaktavya-controls -t vaktavya-public:m1 "$stage"
export VE_CONTROLS_IMAGE=vaktavya-public:m1
docker image inspect --format '{{.Id}}' "$VE_CONTROLS_IMAGE"
docker compose -f infra/compose.vaktavya.yml config --quiet
docker compose -f infra/compose.vaktavya.yml run --rm controls
~~~

Use a matching Linux/Python architecture for wheel selection. Record the local image ID and remove any temporary build image per the approved retention policy. Compose runs the test process with no network, a non-root UID, a read-only filesystem and explicit read-only file mounts. It does not expose the repository, original ZIP, gold cases, services, private snapshots or Git credentials. The reusable image contains only test prerequisites. It must not be used as an application image. The native application stack, database restore and authenticated readiness checks are separate M1 gates.
