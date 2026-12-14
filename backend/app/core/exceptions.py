"""Custom exceptions for the application."""

from __future__ import annotations

from fastapi import HTTPException, status


class AppException(HTTPException):
    """Base application exception."""

    def __init__(self, detail: str, status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR):
        super().__init__(status_code=status_code, detail=detail)


class NotFoundException(AppException):
    """Resource not found."""

    def __init__(self, resource: str, identifier: str):
        super().__init__(
            detail=f"{resource} with identifier '{identifier}' not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )


class ForbiddenException(AppException):
    """Forbidden access."""

    def __init__(self, detail: str = "Forbidden"):
        super().__init__(
            detail=detail,
            status_code=status.HTTP_403_FORBIDDEN,
        )


DOCUMENT_ERRORS = {
    "invalid_filename": (400, "Choose a PDF with a valid filename and no directory separators."),
    "invalid_extension": (400, "Only .pdf files are supported."),
    "file_too_large": (413, "The PDF exceeds the configured per-file upload limit."),
    "empty_pdf": (422, "The PDF is empty. Choose a PDF with at least one page."),
    "invalid_pdf": (422, "The file is not a readable PDF. Export a fresh copy and try again."),
    "missing_pdf": (422, "The stored PDF is missing. Upload a new copy to make it searchable again."),
    "encrypted_pdf": (422, "Password-protected PDFs are unsupported. Upload an unlocked copy."),
    "pdf_parser_timeout": (422, "PDF extraction exceeded its processing deadline."),
    "pdf_parser_limit": (422, "PDF extraction exceeded its resource limits."),
    "pdf_page_limit": (422, "The PDF exceeds the page limit."),
    "pdf_page_text_limit": (422, "A PDF page exceeds the extracted text limit."),
    "pdf_total_text_limit": (422, "The PDF exceeds the total extracted text limit."),
    "pdf_chunk_limit": (422, "The PDF produces too many searchable chunks."),
    "pdf_parser_unavailable": (503, "PDF extraction is temporarily unavailable."),
    "pdf_parser_cancelled": (499, "PDF extraction was cancelled."),
    "no_extractable_text": (422, "This PDF has no extractable text. Upload a PDF with selectable text."),
    "upload_failed": (503, "The upload could not be saved. Try again."),
    "storage_unconfirmed": (503, "The upload could not be confirmed. Check your document list before uploading again."),
    "indexing_failed": (503, "Document indexing failed. Retry processing from your document list."),
    "cleanup_failed": (503, "Document cleanup is incomplete. Retry deletion from your document list."),
    "operation_active": (409, "Another operation is running for this document. Try again shortly."),
    "deletion_pending": (409, "This document is pending deletion. Retry deletion to finish cleanup."),
    "document_not_found": (404, "Document not found."),
}


class DocumentFailure(ValueError):
    """An error that can be reported without exposing storage or provider details."""

    def __init__(self, code: str, *, document_id: str | None = None, state: str | None = None):
        self.code = code
        self.status_code, self.message = DOCUMENT_ERRORS[code]
        self.document_id = document_id
        self.state = state
        super().__init__(self.message)
