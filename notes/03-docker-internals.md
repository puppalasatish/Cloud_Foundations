# 03 · Docker internals

A container is **just a Linux process** with a restricted view of the system (namespaces), a
resource budget (cgroups), a reduced set of privileges (capabilities, seccomp, LSMs) and a
layered filesystem as its root.

```mermaid
flowchart TB
  CLI[docker CLI] -->|REST| D[dockerd]
  D -->|gRPC| CT[containerd]
  CT --> SH[containerd-shim]
  SH --> RC[runc]
  RC -->|clone + namespaces + cgroups + pivot_root| P[container process<br/>PID 1 inside]
```

`runc` sets everything up and exits; the shim keeps stdio and the exit code. Kubernetes talks to
containerd (or CRI-O) through the CRI – Docker isn't needed on nodes.

## Namespaces – what the process can *see*

| Namespace | Isolates |
|---|---|
| `pid` | Process IDs (the app is PID 1 – it must handle SIGTERM) |
| `net` | Interfaces, routes, ports (each pod has its own) |
| `mnt` | Mount table / root filesystem |
| `uts` | Hostname |
| `ipc` | SysV IPC, POSIX queues |
| `user` | UID/GID mapping (root in container ≠ root on host, if enabled) |
| `cgroup` | View of the cgroup tree |

All containers in a Kubernetes pod share `net` (and optionally `ipc`/`pid`), which is why they
can talk over `localhost`.

## cgroups – what the process can *use*

* **CPU**: `cpu.max` (quota/period) → a limit of `500m` means 50 ms per 100 ms; going over
  means **throttling**, not killing.
* **Memory**: `memory.max` → going over means the kernel **OOM-kills** the process (exit 137).
* Also pids, block IO. cgroup v2 is the default on modern distros.

Requests in Kubernetes are scheduling hints + CPU shares; limits become these cgroup values.

## Image layers

```mermaid
flowchart BT
  L1["base: python:3.13-slim"] --> L2["venv with dependencies (builder stage)"]
  L2 --> L3["common/ source"]
  L3 --> L4["service source"]
  L4 --> RW["container writable layer (thin, discarded)"]
```

* Each instruction that changes files creates a content-addressed, read-only layer;
  overlayfs stacks them. Layers are shared between images and pulled once.
* **Order for caching**: things that change rarely first (deps), code last. Changing one `.py`
  file here rebuilds only the last layer.
* Deleting a file in a later layer does **not** shrink the image – it's still in the earlier
  layer. That's why secrets must never be `COPY`'d even temporarily (use build secrets).

## Image hardening checklist (what the Dockerfiles here do)

| Practice | Why | Where |
|---|---|---|
| Multi-stage build | Build tools and caches stay out of the final image | `builder` → `runtime` |
| Slim, pinned base | Fewer packages = fewer CVEs; reproducible | `python:3.13-slim-bookworm` (pin by digest in real pipelines) |
| Non-root user with fixed UID | Limits damage on escape; works with `runAsNonRoot` | `USER 10001:10001` |
| Code owned by root | App can't modify itself | default `COPY` ownership |
| Read-only root FS | Blocks dropping tools/binaries at runtime | `read_only: true` / `readOnlyRootFilesystem` + `/tmp` emptyDir |
| Drop all capabilities, no-new-privileges | Removes `CAP_NET_RAW` etc. | compose `cap_drop`, K8s `securityContext` |
| Exec-form `CMD` | App is PID 1 and gets SIGTERM directly | `CMD ["uvicorn", ...]` |
| `HEALTHCHECK` | Compose can wait for real health | `/healthz` via urllib (no curl needed) |
| `.dockerignore` | Smaller context, no tests/venvs/.env leaking in | `app/.dockerignore` |
| Scan + SBOM | Know what you ship | `docker scout` / Trivy / Syft in CI |
| Sign images | Verify provenance at deploy time | cosign (not wired up here) |

## Networking quick facts

* Default **bridge** network: containers get private IPs; `-p 8000:8000` adds a DNAT rule.
* User-defined networks (what compose creates) add **DNS by service name** – that's why
  `CATALOG_URL=http://catalog:8001` works.
* `host` network: no isolation, no port mapping.

## Storage

* Writable layer: ephemeral, slow-ish (copy-on-write).
* **Volumes**: managed by Docker, survive container removal.
* **Bind mounts**: host path into the container (handy for dev, avoid in prod).
* `tmpfs`: memory-backed, used here for `/tmp` with a read-only root.
