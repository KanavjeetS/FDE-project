# Destroying the staging stack (ADR-24 D11)

`terraform destroy` removes the hosts, network, IAM, alarms and SSM parameters. It deliberately
**fails on the artifacts bucket**: `aws_s3_bucket.artifacts` has `lifecycle { prevent_destroy = true }`
because it holds backups (`backups/`) and the releases. Nothing here is run without the owner's yes.

## Normal teardown (keep the data)

1. `make deploy-stop` is usually enough (stopped instances cost only EBS).
2. To remove compute but keep the bucket: `terraform -chdir=infra/terraform destroy
   -target=aws_instance.host` (plus any other targets you want gone). A plain `destroy` stops with
   "Instance cannot be destroyed" on the bucket and removes nothing past that point; use targets.

## Full teardown (delete the bucket too)

Only after confirming no backup in `backups/` is still needed.

1. Remove the guard: delete the `lifecycle { prevent_destroy = true }` block from
   `aws_s3_bucket.artifacts` in `infra/terraform/storage.tf` (local edit, do not commit it).
2. The bucket is versioned, so emptying it must delete every version and delete marker (a plain
   `aws s3 rm --recursive` is not enough). Use the console "Empty" action, or
   `aws s3api list-object-versions` piped to `aws s3api delete-objects`, after reviewing the list.
3. `terraform -chdir=infra/terraform destroy`.
4. Restore the `prevent_destroy` block.

Alternative that keeps AWS objects out of Terraform's way: `terraform state rm aws_s3_bucket.artifacts`
(and its `_versioning`, `_lifecycle_configuration`, `_public_access_block`, `_policy` siblings) before
`destroy`, then delete the bucket by hand later.

## Audit-anchor bucket

`aws_s3_bucket.audit` has Object Lock in GOVERNANCE mode (`audit_lock_days`). Objects cannot be
deleted until their retention passes, unless a principal with `s3:BypassGovernanceRetention` deletes
them. Expect destroy to fail on this bucket while anchors are within retention; wait it out, or use a
bypass delete with explicit owner approval.

## After destroy

Check Billing the next day. SSM parameters are removed with the stack; the `/ct/staging/*` secret
values are gone, so run `infra/deploy/push_secrets.sh` again after a re-apply.
