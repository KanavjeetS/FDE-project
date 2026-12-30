"""Generate disposable public plumbing controls. No signing key is persisted."""

import argparse
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from custody import FILES, prepare
from receipt import COHORTS, GOLD, LANES, NEGATIVES, decode, encode, read, require, sha, verify


def token(value):
    return sha(f"public plumbing example {value}".encode())


def source_id(n):
    return sha(encode([token(f"source-{n % 2}")]))


def sample():
    sizes = COHORTS | {"judge_calibration": 100, "judge_holdout": 100}
    lanes = [name for name, count in LANES.items() for _ in range(count)]
    lanes += ["multi_hop"] * (sizes["blind_release"] - len(lanes))
    for cohort, size in sizes.items():
        for n in range(size):
            key = f"sample-{cohort}-{n}"
            release = cohort == "blind_release"
            lane = lanes[n] if release else None
            case = {
                "case_id": key,
                "tenant_id": "synthetic",
                "as_of": "2027-03-01T12:00:00Z",
                "query": f"PUBLIC TEST ONLY {key}",
                "actor_scope": ["mock"],
                "split": "development" if cohort == "validation" else cohort,
                "source_family_id": f"family-{cohort}",
                "expected_disposition": "abstain",
                "acceptable_evidence": [],
                "required_facts": [],
                "expected_action_state": None,
                "oracle_reason": "test-only placeholder",
                "labeler_ids": ["fake-a", "fake-b"],
                "adjudication_receipt": token(key),
                "critical_slice": "plumbing",
            }
            meta = {
                "cohort": cohort,
                "case_id": key,
                "question_cluster": token(key),
                "entity_clusters": [token(cohort)],
                "related_families": [],
                "dataset": source_id(n),
                "seed": token(f"seed-{n % 3}"),
                "primary": lane,
                "lanes": [lane] if release else [],
                "negatives": [sorted(NEGATIVES)[n % 8]] if release and n < 100 else [],
            }
            if release and n == 0:
                meta["lanes"].append("acl")
            yield case, meta


def build(root, schema):
    raw = read(schema, 65536)
    require(sha(raw) == GOLD, "wrong schema")
    (root / "gold.schema.json").write_bytes(raw)
    gold, meta = zip(*sample(), strict=True)
    data = {name: encode({"public_placeholder": name}) for name in FILES}
    data["gold.jsonl"] = b"\n".join(map(encode, gold))
    data["groups.jsonl"] = b"\n".join(map(encode, meta))
    (root / "objects").mkdir()
    for i in range(2):
        (root / "objects" / token(f"source-{i}")).write_bytes(
            f"public plumbing example source-{i}".encode()
        )
    data["sources.json"] = encode({source_id(i): [token(f"source-{i}")] for i in range(2)})
    data["seeds.json"] = encode(
        {token(f"seed-{i}"): f"public plumbing example seed-{i}" for i in range(3)}
    )
    for name, value in data.items():
        (root / name).write_bytes(value)
    artifacts = {k: sha(v) for k, v in data.items()}
    (root / "manifest.json").write_bytes(encode({"purpose": "rehearsal", "artifacts": artifacts}))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("schema", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        build(Path(scratch), args.schema)
        raw = prepare(Path(scratch), "rehearsal")
    signer = Ed25519PrivateKey.generate()
    key = signer.public_key().public_bytes_raw()
    verify(raw, signer.sign(raw), key, sha(key), sha(raw), "rehearsal")
    print("Rehearsal only. Placeholder rows, not distinct benchmark questions or human labels.")
    print(decode(raw)["cohorts"])
    print("Detached signature round trip OK. No custody or release credit.")


if __name__ == "__main__":
    main()
