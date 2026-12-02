"""Exercise the running API/worker in mock mode, optionally with local documents."""

import argparse
import asyncio
import json
import os
from uuid import uuid4

import httpx


async def demo(base: str, documents: bool, timeout: float) -> dict[str, str]:
    token = os.environ["OPERATOR_API_TOKEN"]
    async with httpx.AsyncClient(
        base_url=base, headers={"Authorization": f"Bearer {token}"}, timeout=60
    ) as client:

        async def send(method: str, path: str, **kwargs):
            response = await client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

        async def wait(path: str, expected: str, **kwargs):
            async with asyncio.timeout(timeout):
                while True:
                    value = await send("GET", path, **kwargs)
                    if value["status"] == expected:
                        return value
                    if value["status"] in {"failed", "cancelled", "paused_quota"}:
                        raise RuntimeError("Workflow stopped before demo completion")
                    await asyncio.sleep(0.5)

        # Inspect the authenticated API contract; submissions never authorize live calls.
        schema = await send("GET", "/openapi.json")
        assert "paths" in schema
        project = await send("POST", "/api/v1/projects", json={"name": f"Demo {uuid4().hex[:8]}"})
        pid = project["id"]
        params = {"project_id": pid}
        if documents:
            uploaded = await send(
                "POST",
                f"/api/v1/projects/{pid}/documents",
                params={"filename": "leases.md"},
                headers={"Idempotency-Key": "demo-document", "Content-Type": "text/markdown"},
                content=(
                    b"# Synthetic feature\n"
                    b"Synthetic feature: Option A satisfies the required feature.\n"
                ),
            )
            document_id = uploaded["id"]
            document_path = f"/api/v1/projects/{pid}/documents/{document_id}"
            await wait(document_path, "extracted")
            indexed = await send("POST", document_path + "/indexes")
            await wait(document_path + f"/indexes/{indexed['id']}", "ready")
        run = await send(
            "POST",
            "/api/v1/research/runs",
            headers={"Idempotency-Key": "demo-first"},
            json={
                "project_id": pid,
                "question": (
                    "Compare synthetic worker lease options; preserve exact document citations."
                ),
            },
        )
        rid = run["id"]
        path = f"/api/v1/research/runs/{rid}"
        await wait(path, "awaiting_review", params=params)
        response = await client.get(path + "/report", params=params)
        response.raise_for_status()
        brief = response.json()
        if documents and not any(r.get("document_id") == document_id for r in brief["references"]):
            raise RuntimeError("Document retrieval did not produce the expected citation")
        revision = int(response.headers["Report-Revision"])
        await send(
            "POST",
            path + "/review",
            params=params,
            headers={"Idempotency-Key": "demo-review"},
            json={"revision": revision, "decision": "approve"},
        )
        await wait(path, "approved", params=params)
        ticket = await send(
            "POST",
            path + "/tickets",
            params=params,
            headers={"Idempotency-Key": "demo-ticket"},
            json={"revision": revision, "proposal_id": brief["proposed_tickets"][0]["id"]},
        )
        memory = await send(
            "POST",
            f"/api/v1/projects/{pid}/memories",
            json={
                "id": str(uuid4()),
                "kind": "decision",
                "content": "Synthetic worker lease decision retained for this demo.",
                "source_run_id": rid,
            },
        )
        await send(
            "POST",
            f"/api/v1/projects/{pid}/memories/{memory['id']}/decision",
            json={
                "decision": "approved",
                "actor": "demo-operator",
                "reason": "Explicitly selected synthetic demo memory",
            },
        )
        follow = await send(
            "POST",
            "/api/v1/research/runs",
            headers={"Idempotency-Key": "demo-follow"},
            json={
                "project_id": pid,
                "thread_id": run["thread_id"],
                "question": "Revisit the synthetic worker lease decision with previous context.",
            },
        )
        await wait(f"/api/v1/research/runs/{follow['id']}", "awaiting_review", params=params)
        return {
            "project_id": pid,
            "approved_run_id": rid,
            "ticket_id": ticket["id"],
            "memory_id": memory["id"],
            "follow_up_run_id": follow["id"],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--documents",
        action="store_true",
        help="Requires prepared model cache and shared upload storage",
    )
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    # The server independently requires allow_live=true for Gemini; this demo never sends it.
    try:
        print(json.dumps(asyncio.run(demo(args.api, args.documents, args.timeout)), indent=2))
    except Exception:
        parser.exit(
            1, "Demo failed; check mock-mode API/worker readiness and retained demo project data.\n"
        )


if __name__ == "__main__":
    main()
