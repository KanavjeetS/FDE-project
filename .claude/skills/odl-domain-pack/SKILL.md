---
name: odl-domain-pack
description: How to write and change the open-foundry `p2p` domain pack (ODL schema, link types, action manifests, OpenFGA permissions, seeds). Use for anything under packs/ or platform/open-foundry.
---
# Writing the p2p pack

- Start from `spike/p2p-pack` and the upstream guide `platform/open-foundry/docs/first-domain-pack.md`; copy syntax from `platform/open-foundry/domain-packs/supply-chain`.
- Files: `pack.yaml` (name, namespace `ct.p2p`, dependency `openfoundry.core`), `schema/*.odl`, `actions/*.yaml`, `permissions/*.fga`, `seeds/*.yaml`.
- Every object type needs: `id: ID! @primary`, a natural unique key (`@unique @indexed`), and the provenance columns agreed in DESIGN §4.
- Actions: `@actionType(permission: "can_x")` in ODL + a YAML manifest with CEL `preconditions` (each with an `error`), `effects`, optional `sideEffects` (webhook), `rollback.onSideEffectFailure`.
- Permissions: every action permission maps to roles in the `.fga` model; viewer/editor relations on every type.
- Validate with the repo's pack tooling (`pnpm --filter @openfoundry/cli ...` see upstream docs) and test in **production mode**; dev mode stubs CEL and permissions to allow-all.
- Consent: object types here hold no personal data; follow the setting chosen in docs/OPEN_FOUNDRY.md.
