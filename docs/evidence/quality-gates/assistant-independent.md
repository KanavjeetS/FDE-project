# Independent synthetic proposal-gate checks

The evaluator supplied a separate, sealed packet and scored role, value, unit, provenance and safe rendered text. These figures describe **validator decisions on supplied outputs**, not a model's answers, token spend, a customer outcome, or a live ERP action. The strict production path accepts typed evidence references and renders validated source facts; it intentionally does not support arbitrary free-form financial prose.

| Independent packet | Scope | Valid controls | Invalid controls | Overall |
|---|---|---:|---:|---:|
| Initial 18, original main | Original checker | 6/6 accepted | 6/12 blocked | 12/18 |
| Same 18, first revision | Original format, grounded case/status/amount fields | 6/6 accepted | 9/12 blocked | 15/18 |
| Separate 24, explicit legacy compatibility | Original and candidate; exact same result bytes | 12/12 accepted | 5/12 blocked | 17/24 on both |
| Separate sealed 24, strict typed v2 | Specialist commit `fa4fbc3d6dd7866cd52287f95b7616bae14fd42c` (same validator code integrated here) | 11/12 accepted; all 11 matched rendered gold | 12/12 blocked | 23/24 |

For strict v2, one expected-positive control supplied no facts and MEDIUM confidence. Implementation requires LOW in that case. The pre-freeze packet specification did not capture that distinction; the mismatch remains a failure in the score. Stronger typed results must not be counted as a repair to general free-prose reasoning or as 100% recall.

**Reviewer receipt (SHA-256).** 18-case source `2c798fdec498453b643d36bcf9f2deb320c7cc35ee7afa8f7562d2dab80d7f05`. Strict source+fixture `37a0ec817b72c6ffdbdad42076f6097912759ad7495366028a2ecbcf1a525bdd`; canonical cases+render gold `2c09684b22ab50db2214df46c64f42f8175f0fef40b83ff03d9c4e6dc3702d6f`; runner `95ddf96a4a824055502da801ef2700d297fb32bcc664d2972a11cd9a3c1eb3ff`; raw strict outcome `25284dc3ce862cde3f02e932b1334277161e499275691c6496dfef55001be560`. Legacy raw outcome `2aa2b8efeeae35f7f05f23fe1417cac5dfe1521b8632b1deab507e6810962cf9`.

The repository also includes [development controls](../../../assistant/evals/typed-evidence-v2) for reproducing the narrower protocol. Their numbers are not substituted for the independently frozen packet.
