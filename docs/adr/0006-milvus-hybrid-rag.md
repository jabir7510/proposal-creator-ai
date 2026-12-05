# ADR 0006: One versioned Milvus collection with hybrid search

Status: Accepted (2026-12-05)

## Context
Spec 6.2-6.3. Milvus v2.5.4 supports BM25 full-text search.

## Decision
Collection `proposal_chunks_v1` with dense and BM25 sparse vectors, fused with Reciprocal Rank Fusion. The schema adds `catalog_status`, which the spec's provider filter needs. Filters are built only inside the vector repository from a server-side scope; a prospect search without a prospect ID raises. Model, dimension or chunker changes require a new collection version.

## Consequences
Isolation is logical, not physical. No claim of physical isolation is made.
