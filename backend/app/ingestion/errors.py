"""Safe rejection codes for uploaded files. The code and message are shown to users; they never
contain parser output, file contents or exception text."""

from enum import StrEnum


class RejectReason(StrEnum):
    UNSUPPORTED_TYPE = "unsupported_type"
    SIGNATURE_MISMATCH = "signature_mismatch"
    FILE_TOO_LARGE = "file_too_large"
    EMPTY_FILE = "empty_file"
    MACRO_ENABLED = "macro_enabled"
    ENCRYPTED_FILE = "encrypted_file"
    ARCHIVE_TOO_LARGE = "archive_too_large"
    ARCHIVE_UNSAFE_PATH = "archive_unsafe_path"
    CORRUPT_FILE = "corrupt_file"
    TOO_MANY_PAGES = "too_many_pages"
    UNSUPPORTED_ENCODING = "unsupported_encoding"
    MALWARE_DETECTED = "malware_detected"
    DUPLICATE_FILE = "duplicate_file"
    UPLOAD_SIZE_MISMATCH = "upload_size_mismatch"


REJECT_MESSAGES: dict[RejectReason, str] = {
    RejectReason.UNSUPPORTED_TYPE: "This file type is not supported. Upload PDF, DOCX, XLSX, PPTX, "
    "CSV or TXT.",
    RejectReason.SIGNATURE_MISMATCH: "The file content does not match its extension.",
    RejectReason.FILE_TOO_LARGE: "The file is larger than the upload limit.",
    RejectReason.EMPTY_FILE: "The file is empty.",
    RejectReason.MACRO_ENABLED: "Macro-enabled Office files are not accepted. Save the file "
    "without macros and upload it again.",
    RejectReason.ENCRYPTED_FILE: "Password-protected or encrypted files cannot be processed. "
    "Remove the password and upload it again.",
    RejectReason.ARCHIVE_TOO_LARGE: "The file expands to more data than allowed (possible "
    "compression bomb).",
    RejectReason.ARCHIVE_UNSAFE_PATH: "The file contains unsafe internal paths.",
    RejectReason.CORRUPT_FILE: "The file is damaged or could not be read.",
    RejectReason.TOO_MANY_PAGES: "The document has more pages, rows or cells than allowed.",
    RejectReason.UNSUPPORTED_ENCODING: "The text encoding of this file is not supported.",
    RejectReason.MALWARE_DETECTED: "The malware scanner flagged this file.",
    RejectReason.DUPLICATE_FILE: "An identical file was already uploaded for this lead.",
    RejectReason.UPLOAD_SIZE_MISMATCH: "The uploaded file size does not match the declared size.",
}


def reject_message(code: str | None) -> str | None:
    if code is None:
        return None
    try:
        return REJECT_MESSAGES[RejectReason(code)]
    except ValueError:
        return "The file was rejected."


class FileRejectedError(Exception):
    """A permanent, user-explainable validation failure."""

    def __init__(self, reason: RejectReason) -> None:
        super().__init__(reason.value)
        self.reason = reason
