"""End-to-end smoke test against a running gateway.

Works the same for `python scripts/run_local.py`, docker compose, or a
port-forwarded Kubernetes Service:
    python scripts/smoke_test.py --base-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid

import httpx


def wait_ready(client: httpx.Client, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if client.get("/api/status").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit("gateway/upstreams did not become ready in time")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    with httpx.Client(base_url=args.base_url, timeout=5) as client:
        wait_ready(client)

        books = client.get("/api/books").json()
        print(f"books: {[b['id'] for b in books]}")
        book_id = books[0]["id"]
        stock_before = client.get(f"/api/books/{book_id}").json()["stock"]

        key = uuid.uuid4().hex
        order_req = {"book_id": book_id, "quantity": 1, "customer": "smoke"}
        first = client.post("/api/orders", json=order_req, headers={"Idempotency-Key": key})
        replay = client.post("/api/orders", json=order_req, headers={"Idempotency-Key": key})
        assert first.status_code == 201, first.text
        assert replay.json()["id"] == first.json()["id"], "idempotent replay returned a new order"
        order_id = first.json()["id"]
        replayed = replay.headers.get("idempotent-replayed")
        print(f"order placed: {order_id} (replayed on retry: {replayed})")

        stock_after = client.get(f"/api/books/{book_id}").json()["stock"]
        assert stock_after == stock_before - 1, (stock_before, stock_after)

        cancelled = client.post(f"/api/orders/{order_id}/cancel").json()
        assert cancelled["status"] == "CANCELLED"
        assert client.get(f"/api/books/{book_id}").json()["stock"] == stock_before
        print("cancel + compensation ok")

        print(f"top books (event-driven read model): {client.get('/api/stats/top-books').json()}")
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
