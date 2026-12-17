# logic/conformance

pm4py conformance checking. AGPL-3.0 code is kept in this member on purpose, so the rest of the workspace stays isolated from it (DESIGN §6). Package: `ct_conformance`.

## Lab

    make conformance-lab FLOW=THREE_WAY_INV_AFTER_GR

Flows: `THREE_WAY_INV_AFTER_GR`, `THREE_WAY_INV_BEFORE_GR`, `TWO_WAY`, `CONSIGNMENT`. For each flow the lab takes the top variants by frequency (ties by variant string), computes token-replay fitness against a hand-built reference net, and computes alignments per variant under a time limit (default 10 s). It writes `data/work/conformance/<flow>.json` (git-ignored). `--variants N` and `--time-limit S` change the limits; the report records the time limit it used (`time_limit_seconds`).

pm4py is imported only inside `ct_conformance` (PHASE_4_PLAN L28). The lab is teaching material and is not part of any gate or control.
