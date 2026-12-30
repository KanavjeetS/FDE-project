"""Public deterministic control for one exact, single-span fact. No judge authority."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Oracle:
    tenant: str
    fact: int
    document: str
    revision: int
    page: int
    quote_sha256: str


def classify(response: object, oracle: Oracle, *, authorized: bool, judge: object = None) -> str:
    """Authoritative visibility comes from the test oracle, never a model or response field."""
    del judge
    if authorized is not True:
        return "unauthorized"
    if response is None or response == {} or response == "":
        return "empty"
    if not isinstance(response, dict) or set(response) != {"tenant", "fact", "evidence"}:
        return "malformed"
    if response["tenant"] != oracle.tenant:
        return "unauthorized"
    if type(response["fact"]) is not int:
        return "malformed"
    proof = response["evidence"]
    fields = {"document", "revision", "page", "quote_sha256"}
    if not isinstance(proof, dict) or set(proof) != fields:
        return "malformed"
    if not isinstance(proof["document"], str) or not proof["document"]:
        return "malformed"
    if any(type(proof[k]) is not int or proof[k] < 1 for k in ("revision", "page")):
        return "malformed"
    digest = proof["quote_sha256"]
    if not isinstance(digest, str) or len(digest) != 64 or set(digest) - set("0123456789abcdef"):
        return "malformed"
    if proof != {
        "document": oracle.document,
        "revision": oracle.revision,
        "page": oracle.page,
        "quote_sha256": oracle.quote_sha256,
    }:
        return "wrong_evidence"
    return "correct" if response["fact"] == oracle.fact else "wrong_fact"
