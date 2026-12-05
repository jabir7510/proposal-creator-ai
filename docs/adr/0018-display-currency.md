# ADR 0018: Display currency in the browser

## Status
Accepted, 2026-12-05.

## Context
Users want to read dashboard amounts in Indian rupees. Money is stored as `NUMERIC(14,2)` with an
ISO currency, and estimates, approvals and documents are bound to those stored values.

## Decision
- A "Currency" choice (USD or INR) in the app sidebar, remembered per browser in `localStorage`.
- Conversion happens only in the frontend, in one module (`features/currency/money.ts`), at a fixed
  rate of USD 1 = INR 95, for amounts stored in USD. Other currencies are shown unchanged.
- Nothing stored or sent to the API changes. Inputs keep taking the stored currency.
- Rendered proposals (PDF, slides, previews), email text and other server-written prose stay in the
  stored currency, so an approval always refers to the exact document that is sent.

## Consequences
- The rate is not a live exchange rate; changing it needs a frontend release.
- A user with INR selected sees rupees on screen and USD inside the proposal document; the screens
  say so.
