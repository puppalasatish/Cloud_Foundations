# Kubernetes manifests

```
k8s/
├── base/                 # everything the app needs, environment-neutral
│   ├── namespace.yaml    # Pod Security "restricted" enforced
│   ├── catalog.yaml      # ServiceAccount + Deployment + Service (same shape for orders/gateway)
│   ├── redis.yaml        # demo broker (password from the Secret)
│   ├── secret.yaml       # PLACEHOLDER value only
│   ├── ingress.yaml      # /api -> gateway
│   ├── hpa.yaml          # CPU-based autoscaling with scale-down stabilisation
│   ├── pdb.yaml          # maxUnavailable: 1 for voluntary disruptions
│   ├── networkpolicy.yaml# default-deny + explicit allows
│   └── kustomization.yaml# configMapGenerator -> hashed ConfigMap name
├── overlays/
│   ├── dev/              # 1 replica, DEBUG logs, local images (tag: dev)
│   └── prod/             # 3+ replicas, ghcr.io images, TLS, strict zone spread
└── kind/cluster.yaml     # local 3-node cluster with ingress port mapping
```

Render and validate (same as CI):

```bash
kubectl kustomize k8s/overlays/dev > rendered-dev.yaml
kubeconform -strict -summary -kubernetes-version 1.30.0 rendered-dev.yaml
```

Things I had to think about while writing these:

* **Probes** – `startupProbe` protects slow starts, `livenessProbe` only checks the process
  (`/healthz`), `readinessProbe` checks dependencies the pod owns (`/readyz`). A readiness
  probe that checks *other services* can take the whole system out during a partial outage.
* **Graceful shutdown** – `preStop: sleep 5` gives Endpoints time to drop the pod before
  SIGTERM; uvicorn then drains in-flight requests (`--timeout-graceful-shutdown 20`), all
  inside `terminationGracePeriodSeconds: 30`.
* **Rollouts** – `maxUnavailable: 0, maxSurge: 1` means capacity never dips during a deploy.
* **HPA vs replicas** – once an HPA owns a Deployment, `spec.replicas` in Git is only the
  starting point; re-applying it can briefly fight the autoscaler.
* **NetworkPolicy** needs a CNI that enforces it (Calico, Cilium...). kind's default CNI does not.