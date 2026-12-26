# 04 · Kubernetes core

Kubernetes is a **reconciliation engine**: you declare desired state in the API server, and
controllers keep nudging actual state toward it.

## Architecture

```mermaid
flowchart LR
  subgraph CP["Control plane"]
    API[kube-apiserver]
    ETCD[(etcd)]
    SCH[kube-scheduler]
    CM[controller-manager]
    API <--> ETCD
    SCH --> API
    CM --> API
  end
  subgraph Node["Each worker node"]
    KL[kubelet] --> CRI[containerd]
    KP[kube-proxy / eBPF dataplane]
    CNI[CNI plugin]
  end
  U[kubectl / CI] --> API
  KL --> API
```

| Component | Job |
|---|---|
| **kube-apiserver** | The only thing that talks to etcd; authN → authZ (RBAC) → admission → persist |
| **etcd** | Consistent key-value store for all cluster state (back it up!) |
| **scheduler** | Picks a node for each unscheduled pod |
| **controller-manager** | Runs control loops: Deployment → ReplicaSet → Pods, Endpoints, Nodes... |
| **kubelet** | Makes the pods assigned to its node actually run; runs probes |
| **kube-proxy** / eBPF | Programs Service virtual IPs to pod endpoints |
| **CNI plugin** | Gives every pod an IP and (if supported) enforces NetworkPolicy |

What happens on `kubectl apply -f deployment.yaml`: API server stores the Deployment →
Deployment controller creates a ReplicaSet → ReplicaSet controller creates Pods → scheduler
binds them to nodes → kubelets start containers → readiness passes → EndpointSlices include the
pods → Service traffic reaches them.

## Scheduling

1. **Filter** nodes that *can* run the pod: enough allocatable for the **requests**, matching
   `nodeSelector`/affinity, tolerated taints, free ports, volume topology.
2. **Score** the rest: spreading, affinity preferences, image locality, balanced usage.

Tools I use in the manifests:

* `resources.requests` – what scheduling reserves; `limits` – the cgroup ceiling.
* `topologySpreadConstraints` – spread replicas across zones and hosts
  (`ScheduleAnyway` in dev, `DoNotSchedule` for zones in prod).
* Taints/tolerations – keep general workloads off special nodes (system pool in the AKS example).
* `PodDisruptionBudget` – limits *voluntary* evictions (drains, upgrades), not crashes.

QoS classes follow from requests/limits: **Guaranteed** (req = lim), **Burstable**, **BestEffort**
(none – first to be evicted).

## Probes

| Probe | Question | Failure means |
|---|---|---|
| `startupProbe` | Has it finished starting? | Other probes wait; after `failureThreshold` the container restarts |
| `livenessProbe` | Is the process wedged? | Container restart |
| `readinessProbe` | Should it get traffic now? | Removed from Service endpoints (no restart) |

Mistakes I try to avoid: liveness checking a database (one DB blip restarts every pod), no
startup probe on slow apps (killed in a restart loop), readiness that depends on *other*
services (cascading outage). Here `/healthz` is process-only and `/readyz` checks only the
pod's own broker connection and drain state.

## Rollout strategies

```mermaid
flowchart LR
  A[RollingUpdate] --- B[Recreate] --- C[Blue/Green] --- D[Canary]
```

| Strategy | How | Trade-off |
|---|---|---|
| **RollingUpdate** (default) | Replace pods gradually (`maxSurge`, `maxUnavailable`) | Two versions live at once → APIs must be backward compatible |
| **Recreate** | Kill all, then start new | Downtime; ok for singletons that can't run twice |
| **Blue/Green** | Run new stack beside old, switch the Service selector | Instant rollback, double capacity |
| **Canary** | Send a small % to the new version, watch SLOs, then widen | Needs traffic splitting (ingress/mesh/Argo Rollouts) |

```bash
kubectl -n bookshelf-dev rollout status deploy/orders
kubectl -n bookshelf-dev rollout history deploy/orders
kubectl -n bookshelf-dev rollout undo deploy/orders
```

Graceful termination order: pod marked Terminating → removed from endpoints (async!) →
`preStop` runs → SIGTERM → app drains → SIGKILL after `terminationGracePeriodSeconds`.
The small `preStop: sleep 5` covers the race between endpoint removal and SIGTERM.

## Autoscaling

| What | Scales | Based on |
|---|---|---|
| **HPA** | Pod replicas | CPU/memory, custom or external metrics |
| **VPA** | Pod requests | Observed usage (don't combine with HPA on the same CPU metric) |
| **Cluster autoscaler / Karpenter** | Nodes | Pending pods that don't fit |
| **KEDA** | Replicas, incl. to zero | Queue length, events |

HPA formula: `desired = ceil(current × currentMetric / target)`. Utilisation is measured against
**requests**, so wrong requests mean wrong scaling. The `behavior.scaleDown` window avoids
flapping.

## RBAC

```mermaid
flowchart LR
  SA[ServiceAccount / User / Group] -->|RoleBinding| R[Role: verbs on resources in one namespace]
  SA -->|ClusterRoleBinding| CR[ClusterRole: cluster-wide]
```

* Roles are additive only – there is no "deny".
* Least privilege: the bookshelf pods use their own ServiceAccount with
  `automountServiceAccountToken: false` because they never call the API.
* Check access: `kubectl auth can-i list secrets -n bookshelf-dev --as system:serviceaccount:bookshelf-dev:orders`.
* Admission adds a second layer: **Pod Security Admission** (`restricted` on the namespace here),
  or policy engines (Kyverno, Gatekeeper).

## Networking

The model: every pod gets its own IP; pods can reach each other without NAT; Services give a
stable virtual IP + DNS name in front of a changing set of pods.

| Object | Purpose |
|---|---|
| `ClusterIP` Service | Internal stable endpoint (`catalog.bookshelf-dev.svc.cluster.local`) |
| `NodePort` / `LoadBalancer` | Expose outside the cluster (L4) |
| **Ingress** (+ controller) | L7 HTTP routing, TLS, host/path rules |
| Gateway API | Newer, role-oriented successor to Ingress |
| **NetworkPolicy** | Pod-level firewall; once a pod is selected, only allowed traffic passes |

```mermaid
flowchart LR
  I[Ingress controller<br/>ns: ingress-nginx] -->|allowed| G[gateway]
  G -->|allowed| C[catalog]
  G -->|allowed| O[orders]
  O -->|allowed| C
  O & C -->|allowed| R[redis]
  X[any other pod] -.->|denied| C
```

The policies in `k8s/base/networkpolicy.yaml` start with **default deny** for ingress *and*
egress, then open DNS and the exact paths above.

## Config and secrets

* ConfigMap via `configMapGenerator` → name gets a content hash → config change = rollout.
  (Helm does the same with a `checksum/config` annotation.)
* Secrets are only base64 – enable encryption at rest, restrict RBAC on `secrets`, and prefer an
  external store (Key Vault/Secrets Manager via CSI driver or External Secrets).
