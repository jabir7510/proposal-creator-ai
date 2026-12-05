#!/usr/bin/env python3
"""End-to-end demo smoke test against the running stack (HTTP only, real workers).

    make smoke        # after `make up && make seed`

Creates a new fictional lead, uploads the synthetic RFP PDF, requirements XLSX, the
prompt-injection briefing and a file that must be rejected, then runs analysis, estimation,
proposal authoring, rendering, approval by a second person and the email send through the
configured SMTP server (Mailtrap sandbox for testing). Uses the live provider selected by AI_PROVIDER.
"""

import asyncio
import hashlib
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from app.core.config import get_settings

API = "http://127.0.0.1:8000/api/v1"
DEMO = Path(__file__).resolve().parents[1] / "assets" / "demo"
TERMINAL = {"succeeded", "failed", "cancelled"}


class Smoke:
    def __init__(self, client: httpx.AsyncClient, password: str) -> None:
        self.c = client
        self.password = password
        self.timings: list[tuple[str, float]] = []

    async def token(self, email: str) -> dict[str, str]:
        r = await self.c.post(f"{API}/auth/login", json={"email": email, "password": self.password})
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    async def call(self, method: str, path: str, h: dict[str, str], expect: int, **kw: Any) -> Any:
        start = time.perf_counter()
        r = await self.c.request(method, f"{API}{path}", headers=h, **kw)
        self.timings.append(
            (f"{method} {path.split('/')[-1] or path}", time.perf_counter() - start)
        )
        if r.status_code != expect:
            raise SystemExit(
                f"{method} {path}: expected {expect}, got {r.status_code} {r.text[:300]}"
            )
        return r.json() if r.content else None

    async def wait_job(
        self, job_id: str, h: dict[str, str], max_wait: float = 180
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            job: dict[str, Any] = await self.call("GET", f"/jobs/{job_id}", h, 200)
            if job["status"] in TERMINAL:
                return job
            await asyncio.sleep(0.5)
        raise SystemExit(f"job {job_id} did not finish in {max_wait}s")

    async def wait_idle(self, lead: str, h: dict[str, str], max_wait: float = 240) -> None:
        """Waits until every job of the lead (including child indexing jobs) is terminal."""
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            page = await self.call("GET", f"/prospects/{lead}/jobs?limit=100", h, 200)
            if all(j["status"] in TERMINAL for j in page["items"]):
                return
            await asyncio.sleep(1)
        raise SystemExit("lead jobs did not finish")

    async def upload(self, lead: str, h: dict[str, str], name: str) -> dict[str, Any]:
        data = (DEMO / name).read_bytes()
        p = await self.call(
            "POST",
            f"/prospects/{lead}/uploads/presign",
            h,
            201,
            json={"filename": name, "size_bytes": len(data)},
        )
        put = await self.c.put(p["upload_url"], content=data, headers=p["headers"])
        put.raise_for_status()
        done = await self.call(
            "POST",
            f"/prospects/{lead}/uploads/complete",
            {**h, "Idempotency-Key": f"complete-{p['document_id']}"},
            202,
            json={"document_id": p["document_id"]},
        )
        await self.wait_job(done["job_id"], h)
        return await self.call("GET", f"/prospects/{lead}/documents/{p['document_id']}", h, 200)


def check(condition: bool, message: str) -> None:
    print(("  ok    " if condition else "  FAIL  ") + message)
    if not condition:
        raise SystemExit(1)


async def main() -> int:
    password = get_settings().demo_user_password.get_secret_value()
    async with httpx.AsyncClient(timeout=60) as client:
        s = Smoke(client, password)
        sales = await s.token("sales@ainsurtech-demo.example.com")
        approver = await s.token("approver@ainsurtech-demo.example.com")
        run = uuid.uuid4().hex[:6]

        print("1. Lead")
        lead = (
            await s.call(
                "POST",
                "/prospects",
                sales,
                201,
                json={
                    "company_name": f"Northwind Mutual smoke {run} (fictional)",
                    "industry": "Insurance",
                    "problem_statement": "Synthetic lead for the demo smoke test.",
                },
            )
        )["id"]
        check(True, f"lead {lead}")

        print("2. Documents")
        pdf = await s.upload(lead, sales, "northwind_mutual_rfp.pdf")
        check(pdf["status"] == "extracted", f"RFP PDF extracted ({pdf['status']})")
        xlsx = await s.upload(lead, sales, "northwind_mutual_requirements.xlsx")
        check(xlsx["status"] == "extracted", f"requirements XLSX extracted ({xlsx['status']})")
        inj = await s.upload(lead, sales, "prompt_injection_briefing.txt")
        check(inj["status"] == "extracted", "prompt-injection briefing extracted as data")
        bad = await s.upload(lead, sales, "rejected_executable_renamed.pdf")
        check(
            bad["status"] == "rejected" and bool(bad["reject_reason"]),
            f"renamed executable rejected ({bad['reject_reason']})",
        )
        await s.wait_idle(lead, sales)

        print("3. Analysis")
        run_job = await s.call(
            "POST",
            f"/prospects/{lead}/analysis-runs",
            {**sales, "Idempotency-Key": f"a-{run}"},
            202,
        )
        job = await s.wait_job(run_job["job_id"], sales)
        check(job["status"] == "succeeded", f"analysis {job['status']} {job['safe_error_code']}")
        reqs = await s.call("GET", f"/prospects/{lead}/requirements?limit=100", sales, 200)
        check(len(reqs["items"]) > 0, f"{len(reqs['items'])} requirements extracted")
        summary = await s.call("GET", f"/prospects/{lead}/analysis/latest", sales, 200)
        text = str(summary).lower()
        check("attacker" not in text, "injected recipient does not appear in the analysis")

        print("4. Estimate")
        draft = await s.call(
            "POST",
            f"/prospects/{lead}/estimates/draft",
            {**sales, "Idempotency-Key": f"e-{run}"},
            202,
        )
        job = await s.wait_job(draft["job_id"], sales)
        check(job["status"] == "succeeded", f"WBS draft {job['status']} {job['safe_error_code']}")
        estimate = await s.call("GET", f"/prospects/{lead}/estimates/current", sales, 200)
        result = estimate.get("result") or {}
        base = next((x for x in result.get("scenarios", []) if x["name"] == "base"), {})
        check(bool(base), f"estimate {result.get('status')}: base total {base.get('total')}")

        print("5. Proposal")
        proposal = await s.call("POST", f"/prospects/{lead}/proposals", sales, 201, json={})
        pid = proposal["id"]
        gen = await s.call(
            "POST",
            f"/proposals/{pid}/generate-artifacts",
            {**sales, "Idempotency-Key": f"g-{run}"},
            202,
        )
        job = await s.wait_job(gen["job_id"], sales, max_wait=300)
        check(job["status"] == "succeeded", f"render {job['status']} {job['safe_error_code']}")
        artifacts = await s.call("GET", f"/proposals/{pid}/artifacts", sales, 200)
        pdf_art, pptx, previews = artifacts["pdf"], artifacts["pptx"], artifacts["previews"]
        check(
            bool(pdf_art and pptx and previews),
            f"PPTX, PDF and {len(previews)} preview pages; warnings: {artifacts['warnings']}",
        )
        check(8 <= (pptx["slide_count"] or 0) <= 14, f"{pptx['slide_count']} slides")
        pdf_bytes = (await client.get(pdf_art["url"])).content
        check(
            hashlib.sha256(pdf_bytes).hexdigest() == pdf_art["sha256"],
            "PDF download matches sha256",
        )

        print("6. Approval and email")
        subject = f"Northwind Mutual proposal {run}"
        await s.call(
            "PUT",
            f"/proposals/{pid}/email-draft",
            sales,
            200,
            json={
                "recipient_email": "claims.director@northwind-mutual.example.com",
                "subject": subject,
                "body": "Please find attached our demonstration proposal for review.",
            },
        )
        await s.call("POST", f"/proposals/{pid}/submit", sales, 200, json={})
        r = await client.post(f"{API}/proposals/{pid}/approve", headers=sales, json={})
        check(r.status_code == 403, f"submitter cannot approve ({r.status_code})")
        await s.call("POST", f"/proposals/{pid}/approve", approver, 200, json={"comment": "OK"})
        deliveries = await s.call("GET", f"/proposals/{pid}/email-deliveries", approver, 200)
        did = deliveries["items"][0]["id"]
        sent = await s.call(
            "POST",
            f"/proposals/{pid}/email-deliveries/{did}/send",
            {**approver, "Idempotency-Key": f"s-{run}"},
            202,
        )
        again = await s.call(
            "POST",
            f"/proposals/{pid}/email-deliveries/{did}/send",
            {**approver, "Idempotency-Key": f"s-{run}"},
            202,
        )
        check(again["job_id"] == sent["job_id"], "repeated send replays the same job")
        job = await s.wait_job(sent["job_id"], approver)
        check(job["status"] == "succeeded", f"send {job['status']} {job['safe_error_code']}")
        deliveries = await s.call("GET", f"/proposals/{pid}/email-deliveries", approver, 200)
        sent_rows = [d for d in deliveries["items"] if d["status"] == "sent"]
        check(len(sent_rows) == 1, "exactly one delivery sent (check the Mailtrap inbox)")
        lead_after = await s.call("GET", f"/prospects/{lead}", sales, 200)
        check(lead_after["status"] == "proposal_sent", f"lead status {lead_after['status']}")

        print("Timings (ms, synchronous requests):")
        slow = sorted(s.timings, key=lambda t: -t[1])[:5]
        for name, seconds in slow:
            print(f"  {seconds * 1000:7.1f}  {name}")
    print("Smoke test passed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
