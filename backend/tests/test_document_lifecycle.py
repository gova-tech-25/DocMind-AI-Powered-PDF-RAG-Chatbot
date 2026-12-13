"""Copy limits and cleanup on the active anonymous PDF storage path."""

from io import BytesIO

from fastapi import HTTPException, UploadFile
import pytest

from test_anonymous_session_api import api, create
from test_session_documents import files, pdf_api, rows
from test_session_vector_index import owner


class CopyOperation:
    """Use a real session owner while restricting these checks to the staging step."""

    def __init__(self, identity):
        self.identity = identity

    async def checkpoint(self):
        return self.identity


def attempt_copy(pdf_api, upload):
    _, token = create(pdf_api)

    async def save():
        operation = CopyOperation(await owner(pdf_api, token))
        return await pdf_api.app.state.session_pdfs.save(operation, upload)

    return pdf_api.http.portal.call(save)


def test_streamed_copy_stops_at_limit_and_removes_the_temporary_file(pdf_api, monkeypatch):
    monkeypatch.setattr(pdf_api.settings, "max_file_size_mb", 1)
    source = BytesIO(b"%PDF-" + b"x" * (3 * 1024 * 1024))
    with pytest.raises(HTTPException) as error:
        attempt_copy(pdf_api, UploadFile(source, filename="large.pdf"))
    assert error.value.status_code == 413
    assert source.tell() == 1024 * 1024 + 1
    assert not files(pdf_api)


def test_read_failure_cleans_up_the_staged_file(pdf_api):
    class InterruptedFile(UploadFile):
        async def read(self, size=-1):
            if self.file.tell():
                raise OSError("synthetic failure")
            return await super().read(size)

    with pytest.raises(HTTPException) as error:
        attempt_copy(pdf_api, InterruptedFile(BytesIO(b"%PDF-"), filename="valid.pdf"))
    assert error.value.status_code == 503
    assert not files(pdf_api)


@pytest.mark.parametrize("filename,status", [(None, 400), ("evil.exe", 415)])
def test_invalid_upload_filename_is_rejected_before_storage(pdf_api, filename, status):
    with pytest.raises(HTTPException) as error:
        attempt_copy(pdf_api, UploadFile(BytesIO(b"%PDF-"), filename=filename))
    assert error.value.status_code == status
    assert not files(pdf_api) and not rows(pdf_api)
