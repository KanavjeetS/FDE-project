"""Build a public, deterministic, offline CI dataset. Never overwrite a learner's data.

Only files are generated; no database connection, network, credentials, or trainer are needed.
On the hosted runner the two output directories are under the fresh checkout's data/ tree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path
from xml.etree.ElementTree import Element, ElementTree, SubElement

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "loader/tests/fixtures"
VERSION = "ci-synthetic-v1"
COMPANY = "companyID_0000"  # required by the public purchase-to-pay rule pack
ORDERS = 1536  # strictly more than the real sample size, so selection is nontrivial
XES = "bpi2019/BPI_Challenge_2019.xes"
OCEL = "bpi2019_ocel/BPIC19.jsonocel"
ARCHIVE = "bpi2019_ocel/BPIC19.zip"
SIM = "ocel_sim/02_p2p.xml"
FORCED_INDICES = (0, 137, ORDERS - 1)


def document(index: int) -> str:
    return f"CI-SYNTH-{index:05d}"


def write_xes(path: Path) -> None:
    log = Element("log", {"xes.version": "1.0", "xmlns": "http://www.xes-standard.org/"})
    for i in range(ORDERS):
        trace = SubElement(log, "trace")
        number = document(i)
        for key, value in {
            "concept:name": f"{number}_00010",
            "Purchasing Document": number,
            "Item": "00010",
            "Company": COMPANY,
            "Vendor": f"CI-VENDOR-{i % 32:02d}",
            "Name": f"Synthetic supplier {i % 32:02d}",
            "Document Type": "NB",
            "Item Type": "Standard",
            "Item Category": "3-way match, invoice after GR",
            "Spend area text": ("IT", "Facilities", "Transport")[i % 3],
            "Goods Receipt": "true",
            "GR-Based Inv. Verif.": "true",
        }.items():
            SubElement(trace, "string", key=key, value=value)
        for day, activity in enumerate(
            ("Create Purchase Order Item", "Record Goods Receipt", "Record Invoice Receipt"),
            start=1,
        ):
            actor = f"CI-OPERATOR-{(i + day) % 32:02d}"
            event = SubElement(trace, "event")
            SubElement(event, "string", key="concept:name", value=activity)
            SubElement(event, "string", key="User", value=actor)
            SubElement(event, "string", key="org:resource", value=actor)
            SubElement(event, "date", key="time:timestamp", value=f"2018-06-0{day}T08:00:00Z")
            SubElement(event, "float", key="Cumulative net worth (EUR)", value=f"{100 + i}.00")
    ElementTree(log).write(path, encoding="utf-8", xml_declaration=True)


def write_inputs(data: Path) -> str:
    """Refuse any existing raw/work directory (including symlinks). Do not mix with real files."""
    raw, work = data / "raw", data / "work"
    if data.is_symlink() or any(p.exists() or p.is_symlink() for p in (raw, work)):
        raise ValueError("requires a clean data directory with no raw or work tree")
    raw.mkdir(parents=True, exist_ok=False)
    work.mkdir(exist_ok=False)
    for folder in ("bpi2019", "bpi2019_ocel", "ocel_sim", "gleif"):
        (raw / folder).mkdir()
    write_xes(raw / XES)
    ocel = (FIXTURES / "bpi_mini.jsonocel").read_bytes()
    (raw / OCEL).write_bytes(ocel)
    with zipfile.ZipFile(raw / ARCHIVE, "x") as archive:
        archive.writestr(zipfile.ZipInfo("BPIC19.jsonocel", (2000, 1, 1, 0, 0, 0)), ocel)
    (raw / SIM).write_bytes((FIXTURES / "sim_mini.xml").read_bytes())
    files = [XES, ARCHIVE, SIM]
    for kind in ("lei2", "repex", "rr"):
        rel = f"gleif/20261202-0000-gleif-goldencopy-{kind}-golden-copy.csv.zip"
        (raw / rel).write_bytes((FIXTURES / f"gleif/{kind}-mini.csv.zip").read_bytes())
        files.append(rel)
    records = [
        {
            "dataset": rel.split("/")[0],  # loader uses gleif for the reference ACL
            "relative_path": rel,
            "sha256": hashlib.sha256((raw / rel).read_bytes()).hexdigest(),
            "verified": True,
            "licence": "AGPL-3.0 (repository synthetic fixtures; not publisher originals)",
            "source_page": f"urn:fde:fixture:{VERSION}",
            "gleif_publish_date": None,
            "downloaded_at": "2000-01-01T00:00:00+00:00",  # fixed fixture epoch, no downloads
        }
        for rel in files
    ]
    manifest = "".join(json.dumps(record, sort_keys=True) + "\n" for record in records).encode()
    (raw / "manifest.jsonl").write_bytes(manifest)
    forced = "".join(f"po.bpi.{COMPANY}.{document(i)}\n" for i in FORCED_INDICES).encode()
    (work / "plant_force.txt").write_bytes(forced)
    digest = hashlib.sha256(forced).hexdigest()
    (work / "plant_force.sha256").write_text(f"{digest}  plant_force.txt\n", encoding="utf-8")
    return hashlib.sha256(manifest).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    args = parser.parse_args()
    digest = write_inputs(args.data)
    print(f"{VERSION}: {ORDERS} synthetic POs, 3 synthetic forced IDs, manifest sha256={digest}")


if __name__ == "__main__":
    main()
