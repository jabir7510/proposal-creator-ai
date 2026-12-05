"""The single state-transition function for uploaded documents.

    pending_upload -> uploaded -> validating -> rejected
                                             -> extracting -> extracted | ocr_required | failed

A retried worker attempt may restart validation from `validating` or `extracting`. Terminal
states are final; soft delete is a separate `deleted_at` flag, allowed from any state.
"""

from app.core.errors import ConflictError
from app.models.documents import Document
from app.models.documents import DocumentStatus as S

ALLOWED: dict[S, frozenset[S]] = {
    S.PENDING_UPLOAD: frozenset({S.UPLOADED, S.REJECTED}),
    S.UPLOADED: frozenset({S.VALIDATING, S.FAILED}),
    S.VALIDATING: frozenset({S.VALIDATING, S.REJECTED, S.EXTRACTING, S.FAILED}),
    S.EXTRACTING: frozenset({S.VALIDATING, S.EXTRACTED, S.OCR_REQUIRED, S.REJECTED, S.FAILED}),
    S.REJECTED: frozenset(),
    S.EXTRACTED: frozenset(),
    S.OCR_REQUIRED: frozenset(),
    S.FAILED: frozenset(),
}


def transition(document: Document, new_status: S) -> None:
    if new_status not in ALLOWED[document.status]:
        raise ConflictError(
            f"Document cannot move from {document.status.value} to {new_status.value}",
            code="invalid_document_transition",
        )
    document.status = new_status
