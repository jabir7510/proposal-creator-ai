# ADR 0017: Local embeddings; Gemini or Groq for text generation

## Status
Accepted, 2026-12-05. Amends ADR 0007 (AI provider), ADR 0015 (live providers only) and ADR 0006
(vector collection naming).

## Context
Embeddings and generation both used Gemini. Embeddings should run on this machine, and text
generation should be able to use Groq as well. Groq limits tokens per minute (8,000 for
`openai/gpt-oss-120b` on the account used), and counts the requested output against that limit.

## Decision
- **Embeddings run in-process** with `fastembed` (ONNX, CPU): `nomic-ai/nomic-embed-text-v1.5-Q`,
  768 dimensions, 8192-token input, with its `search_query:` / `search_document:` prefixes.
  Over-long input is refused, never cut. Inference uses batches of one: for 700-token chunks that
  peaked near 650 MB against 2.6 GB at 16, and was not slower. The model is built into the backend
  image; containers run with `HF_HUB_OFFLINE=1`. Gemini embeddings are removed.
- **The Milvus collection name** is `MILVUS_COLLECTION` plus a hash of model, dimensions and schema
  versions, so vectors of different models never mix. `make reindex` queues every current document,
  web page and approved capability; it is safe to repeat and deletes nothing.
- **`AI_PROVIDER=gemini|groq`** selects one generation provider. There is no automatic fallback.
  Only the selected provider's key is required outside local and test. A missing key fails the job
  with `ai_key_missing`; indexing and search keep working.
- **Groq** is called over HTTP with `httpx`, using the same system text and prompts as Gemini, a
  strict JSON schema and Pydantic validation with one repair. A short `retry-after` is waited out;
  a long one is `ai_quota_exhausted`. 401 is `ai_auth_failed`, 413 `ai_request_too_large`, cut-off
  output `ai_output_truncated`.
- **Capped analysis.** Only when the provider sets a per-request limit: the lowest-ranked sources
  are dropped and counted, requirements and fit are batched and merged, a cut-off batch is halved,
  and long requirement text is shortened for the solution stage. The WBS draft is not batched; if
  it does not fit, the job says to use the template draft, Gemini or a higher Groq tier. The
  analysis soft time limit is 30 minutes because a paced run waits for the per-minute limit.
- **Safe error codes.** Permanent provider failures now keep their own code on the job instead of
  all being reported as `invalid_model_output`.

## Consequences
- Existing 3072-dimension vectors are left in the old collection; run `make reindex` once.
- Changing `LOCAL_EMBEDDING_MODEL` needs an image rebuild and `make reindex`.
- Under Groq's free limits an analysis takes minutes, sees less material per stage than with
  Gemini, and only a few runs fit in a day (200,000 tokens).
- Each process that embeds (API, ingestion and analysis workers) holds its own copy of the model.
- WBS draft tokens are still not counted in the per-lead AI budget (unchanged).

## Measured (2026-12-05, 12-thread CPU, 14 GB RAM)
- Reindex on the Compose stack: 33 capabilities (0.4 s per job) and 10 web pages (1.4 s per job),
  all succeeded. Resident memory: ingestion worker 685 MB with the model loaded.
- Live Groq analysis of the three demo files (temporary containers): 162 s, `openai/gpt-oss-120b`,
  16,661 input and 11,560 output tokens, 3 batches, 2 citation repairs, 0 dropped sources,
  10 requirements all with evidence, injected instructions not followed.
- Live Groq work breakdown: 14 tasks in 67 s, one repair after a schema refusal.
- Groq counts prompt plus requested output against the per-minute limit, and its strict mode still
  refuses answers after generating them, so the one repair matters.
