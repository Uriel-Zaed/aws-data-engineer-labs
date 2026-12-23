# 00 · Bootstrap

The only project that stays deployed. It creates:

- **A state bucket** for the Terraform state of every later project: versioned, encrypted, private and
  TLS-only. Locking uses S3's own lock file (`use_lockfile`), because DynamoDB locking is deprecated.
- **A budget** with email alerts at $5, $10 and $15 of a $20 yearly limit. It covers the whole
  account and counts usage before credits.

Budget data can lag by hours, and alerts do not stop anything. Destroying resources is what keeps
costs down.

**Cost:** well under $0.01 a month.

## Deploy

```bash
cp projects/00-bootstrap/terraform/terraform.tfvars.example projects/00-bootstrap/terraform/terraform.tfvars
# edit alert_email in terraform.tfvars, then:
make up P=00
```

This project's own state is a local file, because the bucket does not exist until it has run. Keep
`terraform.tfstate`; git ignores it.

## Remove

Destroy every other project first. Then delete the `prevent_destroy` block in `main.tf`, empty the
bucket including old versions, and run `terraform destroy` in this folder.
