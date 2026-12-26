# AKS skeleton (example only)

> **Example, not production.** This is a small, readable starting point I wrote to understand
> what a managed Kubernetes cluster needs around it. It has never been pointed at a real
> subscription from this repo and contains no credentials.

What it creates:

| Resource | Why |
|---|---|
| Resource group, VNet, subnet | Network boundary for the nodes |
| Log Analytics workspace | Container logs / metrics (Container Insights) |
| Azure Container Registry | Private images; AKS pulls via `AcrPull` on its kubelet identity (no registry passwords) |
| AKS cluster | System node pool across 3 zones, Azure CNI overlay + Cilium network policy, OIDC + workload identity, optional Entra ID RBAC |
| User node pool `apps` | Autoscaling pool where the bookshelf workloads run |

```bash
cd terraform/aks-example
export TF_VAR_subscription_id="<your subscription id>"
terraform init
terraform fmt -check && terraform validate
terraform plan -var-file=terraform.tfvars   # copy terraform.tfvars.example first
# terraform apply ...   # costs money; destroy when done: terraform destroy
```

Afterwards: `az aks get-credentials ...` (see outputs), push images to the ACR, and deploy
`k8s/overlays/prod` with the image names changed to the ACR login server.

Ideas I left out on purpose: private cluster, Azure Firewall egress, Key Vault CSI driver,
remote state backend (shown commented in `versions.tf`), and policy add-ons.