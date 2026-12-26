# 06 · Cheat sheet

Commands I reach for, grouped by task. `NS=bookshelf-dev` in the examples.

## Docker

| Task | Command |
|---|---|
| Build one service (context is `app/`) | `docker build -f app/orders/Dockerfile -t bookshelf/orders:dev app` |
| Build all + run stack | `docker compose up --build -d` |
| With Prometheus + Grafana | `docker compose --profile observability up -d` |
| Follow logs of one service | `docker compose logs -f orders` |
| Shell into a running container | `docker compose exec orders sh` (slim image has `sh`, not bash) |
| See health status | `docker inspect --format '{{json .State.Health}}' <container>` |
| Resource usage | `docker stats` |
| Image history / layer sizes | `docker history bookshelf/orders:dev` |
| Who am I inside? | `docker run --rm bookshelf/orders:dev id` → `uid=10001` |
| Clean up | `docker compose down -v` · `docker system prune` |
| Scan (if available) | `docker scout cves bookshelf/orders:dev` or `trivy image bookshelf/orders:dev` |

## kind / minikube

| Task | Command |
|---|---|
| Create cluster | `kind create cluster --name bookshelf --config k8s/kind/cluster.yaml` |
| Load local images | `kind load docker-image bookshelf/orders:dev --name bookshelf` |
| minikube equivalent | `minikube start` · `minikube image load bookshelf/orders:dev` |
| Delete | `kind delete cluster --name bookshelf` |

## kubectl – everyday

| Task | Command |
|---|---|
| Render overlay | `kubectl kustomize k8s/overlays/dev` |
| Diff before apply | `kubectl diff -k k8s/overlays/dev` |
| Apply | `kubectl apply -k k8s/overlays/dev` |
| What's running | `kubectl -n $NS get deploy,po,svc,ing,hpa,pdb -o wide` |
| Why is it pending / crashing | `kubectl -n $NS describe pod <pod>` · `kubectl -n $NS get events --sort-by=.lastTimestamp` |
| Logs (all replicas) | `kubectl -n $NS logs -l app.kubernetes.io/name=orders -f --prefix` |
| Previous crash logs | `kubectl -n $NS logs <pod> --previous` |
| Port-forward | `kubectl -n $NS port-forward svc/gateway 8000:8000` |
| Exec | `kubectl -n $NS exec -it deploy/orders -- sh` |
| Debug a distroless/slim pod | `kubectl -n $NS debug -it <pod> --image=busybox --target=orders` |
| Resource usage | `kubectl -n $NS top pods` (needs metrics-server) |
| Restart pods | `kubectl -n $NS rollout restart deploy/orders` |
| Rollout status / undo | `kubectl -n $NS rollout status deploy/orders` · `rollout undo deploy/orders` |
| Scale manually | `kubectl -n $NS scale deploy/orders --replicas=3` |
| Explain a field | `kubectl explain deployment.spec.strategy.rollingUpdate` |

## kubectl – inspection tricks

```bash
# Image of every pod
kubectl -n $NS get po -o custom-columns=NAME:.metadata.name,IMAGE:.spec.containers[*].image

# Which pods back a Service?
kubectl -n $NS get endpointslices -l kubernetes.io/service-name=catalog

# Can this ServiceAccount read secrets? (should be "no")
kubectl auth can-i get secrets -n $NS --as system:serviceaccount:$NS:orders

# Drain a node (respects PDBs)
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data

# Decode a secret value
kubectl -n $NS get secret bookshelf-secrets -o jsonpath='{.data.REDIS_PASSWORD}' | base64 -d
```

## Helm

| Task | Command |
|---|---|
| Lint | `helm lint helm/bookshelf --strict` |
| Render locally | `helm template demo helm/bookshelf -n bookshelf` |
| Install/upgrade | `helm upgrade --install demo helm/bookshelf -n bookshelf --create-namespace` |
| Override values | `--set image.tag=0.1.1` or `-f my-values.yaml` |
| See what's deployed | `helm list -n bookshelf` · `helm get values demo -n bookshelf` |
| Roll back | `helm rollback demo 1 -n bookshelf` |
| Chart test | `helm test demo -n bookshelf` |

## Validation (same as CI)

```bash
ruff check app && (cd app && pytest)
kubectl kustomize k8s/overlays/prod | kubeconform -strict -summary -kubernetes-version 1.30.0 -
helm template demo helm/bookshelf | kubeconform -strict -summary -
terraform -chdir=terraform/aks-example fmt -check
```
