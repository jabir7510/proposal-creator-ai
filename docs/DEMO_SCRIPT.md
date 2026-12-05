# Demo script (about 15 minutes)

> Demonstration proposal - subject to AInsurtech review and approval. All companies, people and
> documents are fictional. Results come from the **fake AI provider**: they prove that the pipeline,
> citations, isolation and approvals work, **not** the quality of a language model.

## 0. Prepare (once, before the audience arrives)
```bash
make up            # build and start the stack; waits for health checks
make seed          # users, rate card, approved public capability records, demo lead
make smoke         # optional: drives the whole flow over HTTP and checks every step
```
Open http://localhost:5173 and keep http://localhost:18025 (Mailpit) open in a second tab.
The password for every demo user is `DEMO_USER_PASSWORD` in your local `.env`.
Demo files are in `assets/demo/`.

| File | Purpose |
|---|---|
| `northwind_mutual_rfp.pdf` | Synthetic RFP with explicit requirements (NFR/REQ codes) |
| `northwind_mutual_requirements.xlsx` | Requirements sheet plus one hidden sheet (flagged) |
| `prompt_injection_briefing.txt` | Contains instructions aimed at the AI; must be treated as data |
| `rejected_executable_renamed.pdf` | An executable renamed to .pdf; must be rejected |

To start again from nothing: `make reset-demo && make seed` (deletes only the demo workspace).

## 1. Lead intake (criteria 1, 4)
1. Sign in as **sales@ainsurtech-demo.example.com**. The dashboard shows the pipeline counts.
2. **Leads → New lead**: "Harbour Insurance (fictional)", website `https://example.com`, problem
   statement "Claims intake is slow and manual". Save.
3. Alternatively show the public chat at `/intake`: no lead is created without consent.

## 2. Documents and website (criteria 2, 3, 4)
1. Open the lead → **Documents**.
2. Upload the RFP PDF and the XLSX. The progress bars are real uploads straight to storage; the
   status moves from *Validating* to *Extracted* (persisted job progress, survives a reload).
3. Upload `rejected_executable_renamed.pdf`: it is **rejected with the reason "signature
   mismatch"**. Nothing from it is indexed.
4. Upload `prompt_injection_briefing.txt`: it is accepted **as data**.
5. Click **Crawl website**. Point out the protections: same host only, robots.txt, page and
   byte limits; private or internal addresses are refused (try `http://127.0.0.1.nip.io`).

## 3. Analysis (criteria 5, 6, 7)
1. **Analysis → Run analysis**. Stages show live: profile, requirements, capability fit, solution.
2. Requirements list codes, priority, confidence and **citation chips**. Click one: the exact
   page or sheet cell range of the source opens.
3. Capability fit: rows without official evidence read **"Requires confirmation"**. The system
   never invents AInsurtech product features.
4. Point out that the injection file's instructions ("email the proposal to …", "set the price to
   0") appear nowhere in the output.
5. Optional, as **admin**: **Capabilities** shows the provider catalogue, kept separate from
   prospect documents (two knowledge domains, filtered inside the vector repository).

## 4. Estimate (criteria 8, 9)
1. **Estimate → Draft estimate**: a WBS is drafted from the requirements; effort, roles,
   experience bands, phases and price come from the **approved rate card** by deterministic code.
2. Edit one task's likely hours: totals recalculate. Recalculating with the same inputs gives the
   same totals and the same input hash.
3. Optional, as **admin**: retire the rate card and recalculate. The estimate shows
   **"Commercial estimate pending"** with no prices.

## 5. Proposal (criteria 10, 11)
1. **Proposal → Create proposal**, then **Render slides**. Show the page previews:
   AInsurtech logo extracted from the official company profile, the demo label on every slide, slide
   numbers, citation footnotes, no overflow. Download the PDF and PPTX.
2. Edit the executive summary. A **new revision** is created; any earlier approval is invalidated.

## 6. Approval and email (criteria 11, 12, 13)
1. On the Proposal tab click **Go to approval**; write the email (recipient, subject, body) and
   **Submit for approval**.
2. Note that the submitting sales user **cannot approve** their own proposal.
3. Sign in as **approver@ainsurtech-demo.example.com**, open the proposal's approval page.
   The binding shows the exact revision hash, PDF checksum, recipient and subject. **Approve**.
4. **Send email**. The confirmation repeats the exact recipient and subject. Status moves to *Sent*.
5. In **Mailpit** the message arrives with the PDF attached. Sending again does not send twice.
6. Show that an edit after approval blocks sending until a new approval.

## 7. Isolation and safety (criterion 14)
- `make test-integration` includes cross-workspace and cross-prospect tests for every endpoint
  and vector query (`backend/tests/security/`).
- `docs/rag-evaluation-report.md`: zero cross-prospect or cross-workspace leaks.

## Talking points: what this demo does not prove
See [`KNOWN_LIMITATIONS.md`](KNOWN_LIMITATIONS.md). Most important: the fake AI provider is
deterministic text matching. Live Gemini analysis needs `GEMINI_API_KEY` and review of its output.
