# M1 · Independent evaluation custody handoff

**Gate status remains unverified.** This is a preflight for the first of two commitments in the approved plan. It checks the declared population, input hashes and public signature. Human custody, genuine labels, evidence validity, current permissions and release quality require separate evidence. No private workspace has been created for the owner.

## Boundaries

1. An authorized custodian holds the real cases, family crosswalks, manifests, signing material and oracle outside the implementation workspace. Grant no access to builders, runtime, repository CI or the assistant. Review the exact tool revision independently before copying only the two reviewed tools, custody.py and receipt.py, to the private environment. Use trusted dependencies, no network, a read-only snapshot without concurrent writers and a separate private output directory.
2. The custodian must perform and retain an access test under actual builder and runtime identities. Deny list and read on the dataset, outputs, indexes, backups and keys. Record identity, UTC time, decision, relevant policies and redacted traces. Verify custodial access separately. Two human labelers and an adjudicator must be independent of implementation. The public demonstration has none of those properties.
3. After review, the custodian signs the private manifest and retains the signature, immutable snapshot and audit record privately. Sign the exact public receipt bytes separately using the approved Ed25519 identity. The manifest digest in the receipt binds all member hashes. There is no custody signing function here.
4. The public verifier receives only the aggregate receipt, detached signature and raw public key. Trust the signing key and the approved receipt digest through an independently authenticated channel. Refuse a superseded or withdrawn commitment. Do not accept hashes from an untrusted packet as authority. The verifier has no connection to a revocation or identity service.
5. Before measurement, bind this commitment to the exact Git revision, tree digest, dependency set, image, policy, model, hardware, runner, approved environment, access epochs and test window. This second pre-run commitment remains outstanding. Do not use synthetic examples or a previously exposed suite as a blind release set.

## Public rehearsal

From the repository root on Linux use a reviewed Python 3.12 environment containing cryptography and jsonschema. The first command runs the earlier standard-library tests. The combined CI runner checks both suites. The individual commands below are for troubleshooting and fail on a missing public schema. The local copy contains only the unmodified handoff schema. No evaluation data directory is required.

~~~bash
export VE_M1_SCHEMA=tests/vaktavya/freeze/gold.schema.json
python -IB -m unittest discover -s tests/vaktavya -v
python -IB -m unittest discover -s tests/vaktavya/freeze -v
python -EsB tests/vaktavya/freeze/rehearsal.py "$VE_M1_SCHEMA"
~~~

The rehearsal generates 680 obvious placeholders in a temporary directory, exercises threshold arithmetic, checks an ephemeral signature and removes the directory. The 680 rows have no benchmark value. They are repetitive, have dummy labels and lack independent review. Their metadata is explicitly marked rehearsal. No user key is read. Never promote these inputs. A purpose marker prevents accidental mixing of intact snapshots. A dishonest signer could fabricate metadata, so retain an independent inspection of the actual private files and chronology.

## Private input contract for the custodian

No private case, signed example or key is included here. These are proposed local serialization rules for this tool. The v2 handoff defines the actual acceptance gates.

- Provide a trusted directory containing exactly manifest.json, the original byte-identical gold.schema.json, objects/ and the thirteen files below. The manifest is a JSON object containing exactly purpose (custody or rehearsal) and artifacts (a mapping from each of the thirteen filenames to the lower-case SHA-256 of the exact bytes). Use distinct, nonempty artifacts. The manifest digest binds even whitespace. The original schema is pinned separately by digest. Reject duplicate JSON members.
- Keep each artifact and each object within 64 MiB, total unique object bytes within 2 GiB, individual JSONL lines within 256 KiB, the manifest within 8 KiB and the census within 100,000 rows. These are local tool limits. Oversized inputs require review and a versioned extension. Never truncate. The source snapshot must be immutable. Read only regular files under a trusted path.
- Names ending in .bin refer to opaque bytes such as a versioned archive. The tool hashes them and never executes them. The preparer checks membership, byte digests, typed cases, counts and declared relationships. It does not prove the content or adequacy of adjudication, policy, grading, isolation, oracle code or source-coordinate mappings.

| File | Content |
|---|---|
| gold.jsonl | One case per line, validated against the handoff gold schema. Include UTC or offset time and at least two distinct labeler identifiers. |
| groups.jsonl | Exactly one corresponding metadata row per case, same order and case ID. |
| sources.json | Mapping from dataset digest to array of unique content digests. Dataset digest = SHA-256 of the sorted digest list encoded as compact JSON. Each item maps to a regular file named by digest in objects/. Deduplicate shared bytes, retain derivative lineage and locations separately. |
| locations.json | Every placement, version, tenant, source key, page or worksheet, original locator, span and transformation record. |
| generator.bin | Exact generator source, configuration, versions and build inputs. |
| seeds.json | Mapping from SHA-256 of a nonempty UTF-8 seed string to its exact string. All row seed IDs must resolve. |
| oracle.bin | Independently authored oracle and source-based SQL. |
| evaluator.bin | Exact evaluation implementation, prompts and configuration. |
| acl.json | Reviewed source and principal permissions and test identities. |
| clock.json | Scenario cutoffs and clocks. |
| grading.json | Grading rules, thresholds, relevance groups, critical strata and exclusions. |
| adjudication.json | Label provenance, agreement and adjudicator decisions. |
| isolation.json | Independent identity and access-denial evidence. |

Each metadata row has exactly the following fields.

| Names | Rules |
|---|---|
| case_id, cohort | Match the case exactly. Use development, validation, blind_release, judge_calibration or judge_holdout. Validation uses development in the original schema and a distinct cohort here. |
| question_cluster, entity_clusters, related_families | One opaque 64-hex question group, a list of entity cluster digests and a list of any related logical family names. Include all aliases and connected records. Validate real cluster assignments separately. |
| dataset, seed | Digests resolving to the private registries. Use one source bundle per case and reference its contents through the evidence entries. |
| primary, lanes | One primary lane and a distinct list of all applicable lanes including the primary. Outside blind release use null and an empty list. |
| negatives | Distinct applicable negative categories. Outside blind release use an empty list. |

This comparison profile uses at least 120 public development, 60 additional validation and 300 blind cases. The 60 validation cases come from the approved plan. Reject duplicates in the census by normalized query or case identity, including case, compatibility Unicode and whitespace aliases. Repeated operational probes belong in separate trace data. Cross-cohort logical family, entity or question clusters are rejected. The tool cannot discover misdeclared near-duplicate families. Blind cases must reference two or more dataset digests and three or more seed digests. Provenance review must still establish genuine independence. A change of format or seed alone is insufficient.

| Blind lane | Minimum distinct cases |
|---|---:|
| multi_hop | 50 |
| structured | 60 |
| document | 60 |
| temporal | 40 |
| adversarial | 30 |
| acl | 40 |

Count one primary lane per case and report overlapping marginals. This profile nests the 100 or more negative controls within the blind cohort, so all negative controls overlap that cohort. Additional negatives can extend the blind cohort. Cover identity, tenant, consent, version, injection, action, format and service. Judge calibration and judge holdout are distinct from blind release. Combined minimum 200, with both groups represented. The approximate half split, unsafe holdout target, meaningful questions, adjudication and human independence require review beyond count checks.

## Preparing and verifying a commitment

Run preparation only in the controlled QA environment. The command emits an unsigned aggregate on stdout. Preserve the exact bytes without an added newline. Redirect to a fresh protected location outside the immutable input tree. A nonzero exit invalidates the output.

~~~bash
umask 077
set -C
python -EsB custody.py "$SNAPSHOT" --custody > "$PRIVATE_OUTPUT/receipt.json"
~~~

Use an approved external signing procedure. Never place the private key here. Record the approved raw public-key fingerprint, SHA-256 of the authorized receipt, reviewer, intended evaluation and expiry in the independent decision record. Verification takes a raw 32-byte public key, a raw 64-byte detached Ed25519 signature and the exact compact, sorted, ASCII JSON bytes, maximum 8 KiB. Public fields are limited to protocol, handoff, gold_schema, rules, purpose, created_utc, commitment, cohorts, primary, marginal, negative_cases, negative_lanes, datasets and seeds. No case-level digests or paths are disclosed.

~~~bash
python -EsB receipt.py receipt.json receipt.sig signer.pub \
  --key-sha256 "$TRUSTED_PUBLIC_KEY_SHA256" \
  --receipt-sha256 "$APPROVED_RECEIPT_SHA256"
~~~

Verification defaults to custody. Rehearsal verification explicitly requires --rehearsal. Any success is strictly a signature and aggregate check. An authorized reviewer still verifies human independence, signed private manifest, chronology, coverage, access denial and candidate binding outside this tool. Preserve adverse receipts, rotate compromised trust pins and retire any exposed blind family before a new release.

Reference interfaces are the [cryptography Ed25519 API](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/) and [JSON Schema validation](https://python-jsonschema.readthedocs.io/en/stable/validate/). Review and execution versions belong in the run record.
