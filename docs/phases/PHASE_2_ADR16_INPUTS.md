# Inputs for ADR-16

- Key separator is `.` (`<prefix>.<source>.<natural>`, for example `inv.fixture.000001`), not `:`: OpenFGA rejects `:` and `#` in object ids (probed 12 Dec 2026). Owner approved the deviation from DESIGN.md:119 on 12 Dec 2026; the migration and the fixture use the dot form.
