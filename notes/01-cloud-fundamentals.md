# 01 · Cloud fundamentals

## Regions, availability zones, edge

```mermaid
flowchart TB
  subgraph Region["Region (e.g. Central India)"]
    direction LR
    subgraph AZ1["AZ 1"]
      N1[nodes]:::n
    end
    subgraph AZ2["AZ 2"]
      N2[nodes]:::n
    end
    subgraph AZ3["AZ 3"]
      N3[nodes]:::n
    end
  end
  Users((Users)) --> Edge["Edge / CDN PoP"] --> LB["Regional load balancer"]
  LB --> N1 & N2 & N3
  classDef n fill:#eef,stroke:#88a
```

| Term | What it is | What it protects against |
|---|---|---|
| **Region** | A geographic area with several data centres | Regional disasters, data-residency rules |
| **Availability Zone** | One or more data centres with independent power/cooling/network, low-latency links to the others | A single data-centre failure |
| **Edge location** | Small PoP close to users (CDN, DNS, WAF) | Latency for static/cached content |

Rules of thumb I use:

* Spread replicas across **zones** by default (`topologySpreadConstraints` in `k8s/base`).
  Cross-*region* is a much bigger decision: data replication, consistency, cost.
* Cross-AZ traffic is usually billed and adds ~1 ms; chatty services can feel it.
* "Multi-AZ" only helps if **state** is multi-AZ too (managed DB with zone redundancy, etc.).

## Service models

| | You manage | Provider manages | Example |
|---|---|---|---|
| **IaaS** | OS, runtime, app, data, scaling | Hardware, virtualisation, network | VMs, block disks |
| **CaaS / managed K8s** | Workloads, manifests, node sizing | Control plane, upgrades (mostly) | AKS, EKS, GKE |
| **PaaS** | App code + config | OS, runtime, scaling | App Service, Cloud Run, Heroku-style |
| **FaaS** | Functions | Everything else, incl. scale-to-zero | Lambda, Azure Functions |
| **SaaS** | Your data and users | The whole application | Email, CRM |

Moving down the table trades **control** for **less operational work**. This repo sits at the
CaaS level: I own the containers and the manifests, not the control plane.

## Shared responsibility

```mermaid
flowchart LR
  subgraph Customer["Customer always owns"]
    D[Data & classification]
    I[Identities & access]
    C[App code & config]
  end
  subgraph Depends["Depends on the service model"]
    OS[OS patching]
    NET[Network controls]
    RT[Runtime]
  end
  subgraph Provider["Provider always owns"]
    P[Physical DCs]
    H[Hosts & hypervisor]
    G[Global network]
  end
```

The line moves with the model: on a VM I patch the OS; on AKS the provider patches the control
plane but **node image upgrades, RBAC, NetworkPolicy and what runs in the pods are still mine**.
A misconfigured public bucket is never the provider's problem.

## Twelve-factor app – how the bookshelf services follow it

| Factor | In this repo |
|---|---|
| 1 Codebase | One repo, many deployables (3 images) |
| 2 Dependencies | Pinned in `app/requirements.txt`, isolated in a venv inside the image |
| 3 Config | Only env vars (`common/config.py`); ConfigMap/Secret in K8s |
| 4 Backing services | Redis is just a URL (`BROKER_URL`); swap for `memory://` locally |
| 5 Build, release, run | Image build → overlay/values pick tag + config → pods run it |
| 6 Processes | Stateless pods; state that matters would go to a DB (in-memory here, by design) |
| 7 Port binding | Each service is self-contained `uvicorn` on its own port |
| 8 Concurrency | Scale out with replicas/HPA, not bigger processes |
| 9 Disposability | Fast start, `preStop` + graceful shutdown on SIGTERM |
| 10 Dev/prod parity | Same image in compose, kind and prod; only config differs |
| 11 Logs | JSON to stdout; the platform ships them |
| 12 Admin processes | Would run as one-off `Job`s with the same image |

## Cost and scaling basics

* **Vertical** scaling = bigger machine (simple, has a ceiling, often needs a restart).
  **Horizontal** = more copies (needs statelessness, gives resilience too).
* Pay-as-you-go vs reserved/savings plans vs spot: spot nodes are fine for stateless,
  interruptible workloads behind a PDB, not for the only replica of anything.
* Right-size from real metrics: requests too high waste money, too low cause noisy-neighbour
  throttling and OOM kills.
