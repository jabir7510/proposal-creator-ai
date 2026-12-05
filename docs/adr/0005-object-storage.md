# ADR 0005: S3 adapter, Garage for application files

Status: Accepted (2026-12-05)

## Context
Spec 4.2-4.3 separates application files from Milvus storage.

## Decision
One S3-compatible adapter. Garage holds uploads and artefacts; Milvus uses its own MinIO with separate credentials. Separate internal and browser-facing endpoints for presigned URLs. Keys are generated server-side. Upload completion re-checks size, SHA-256 and file signature.

## Consequences
Presigned PUT cannot be trusted to enforce limits, so files stay unusable until verified.
