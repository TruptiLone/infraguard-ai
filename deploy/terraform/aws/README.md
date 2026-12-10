# AWS deployment (written and validated, never applied)

This Terraform describes how InfraGuard would run on AWS. It is checked on every push
(`terraform fmt -check` and `terraform validate` in CI) but has **never been applied**: the
project runs locally and in CI only, so it has no cloud bill (ADR-020).

| File | What it creates |
|---|---|
| `network.tf` | VPC, two public and two private subnets across two zones, one NAT gateway |
| `eks.tf` | EKS cluster (private nodes, API endpoint limited to `admin_cidrs`, secrets encrypted with KMS, audit logs), one managed node group, EBS CSI driver with its own Pod Identity role |
| `msk.tf` | Amazon MSK with the same security model as the local broker (ADR-019): TLS only, SASL/SCRAM-SHA-512, one generated password per service user in Secrets Manager, reachable only from the EKS nodes |
| `budget.tf` | Monthly cost budget with alerts at 50% and 80% of actual and 100% of forecast spend |

## How it maps to the local setup

| Local / kind | AWS |
|---|---|
| kind cluster | EKS + managed node group |
| Kafka StatefulSet (`deploy/k8s/base/kafka.yaml`) | Amazon MSK, same SCRAM users and ACL model |
| TimescaleDB StatefulSet | unchanged: a StatefulSet on an encrypted gp3 volume (RDS has no TimescaleDB extension) |
| `make-secrets.sh` random passwords | `random_password` + Secrets Manager |
| Images from GHCR (`release.yml`) | the same images; nodes pull them from GHCR |

The application manifests (`deploy/k8s/base`) would be applied with a new `overlays/eks`
pointing at the MSK bootstrap servers; that overlay is not written yet.

## Checking it

```sh
cd deploy/terraform/aws
terraform fmt -check
terraform init -backend=false
terraform validate
```

## Before anyone applies it

1. Agree on a monthly budget and set `monthly_budget_usd` and `budget_alert_email`.
2. Move state to an S3 backend with locking (local state is fine only for validation).
3. Set `admin_cidrs` to your own address range (the variable refuses `0.0.0.0/0`).
4. Run `terraform plan` and review the cost of EKS, MSK and the NAT gateway, which bill by the
   hour whether or not anything runs.
