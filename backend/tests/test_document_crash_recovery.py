"""Real process crashes against disposable Linux SQLite, PDF and Chroma stores."""

import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from test_session_vector_index import pdf


@pytest.mark.skipif(sys.platform != "linux", reason="Linux parser and private PDF storage")
@pytest.mark.parametrize("phase", ["upload", "publish", "parse", "embed", "index", "delete"])
def test_process_crash_recovery_and_reprocessing(tmp_path, phase):
    payload = pdf("First page", "Second page")
    (tmp_path / "fixture.pdf").write_bytes(payload)
    db = tmp_path / "private" / "sessions.sqlite3"
    script = Path(__file__).with_name("verification") / "document_crash.py"
    backend = Path(__file__).resolve().parents[1]
    env = dict(os.environ, SECRET_KEY="a"*64, ANONYMOUS_SESSION_DB_PATH=str(db),
               ANONYMOUS_PDF_ROOT="", ANONYMOUS_PDF_ENABLED="true", ANONYMOUS_INDEX_ENABLED="true",
               ANONYMOUS_CONVERSATIONS_ENABLED="true", ANONYMOUS_QUERY_ENABLED="false",
               ANONYMOUS_GENERATION_ENABLED="false", CHROMA_PERSIST_DIR=str(tmp_path / "shared-chroma"),
               UPLOAD_DIR=str(tmp_path / "legacy-uploads"), ANONYMOUS_SESSION_MAX_DOCUMENTS="1",
               ANONYMOUS_SESSION_MAX_PDF_BYTES=str(len(payload)), ANONYMOUS_SESSION_MAX_CHUNKS="2",
               ANONYMOUS_SESSION_MAX_VECTORS="2", LLM_METADATA_PROBES="false")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(backend), env.get("PYTHONPATH"))))

    def execute(mode, expected):
        result = subprocess.run([sys.executable, str(script), mode, phase, str(tmp_path)], env=env,
                                cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", timeout=60)
        assert result.returncode == expected, result.stderr[-4000:]

    execute("crash", 83)
    with sqlite3.connect(db) as connection:
        status, pdf_charge, vectors = connection.execute("""
            SELECT status,pdf_bytes_charge,index_units_charge FROM temporary_documents
        """).fetchone()
    assert status == {"upload": "uploading", "publish": "uploading", "delete": "deleting"}.get(phase, "processing")
    assert pdf_charge == len(payload)  # No process-local permit was mistaken for a durable charge.
    paths = list((db.parent / "pdfs").rglob("doc_*"))
    assert [path.suffix for path in paths] == {"upload": [".part"], "delete": []}.get(phase, [".pdf"])
    if phase in {"parse", "embed", "index", "delete"}:
        assert vectors == 2
    if phase == "parse":
        import time

        pid = int((tmp_path / "parser.pid").read_text())
        end = time.monotonic() + 3
        while Path(f"/proc/{pid}").exists() and time.monotonic() < end:
            time.sleep(.03)
        assert not Path(f"/proc/{pid}").exists(), "Parser survived loss of its parent"
    if phase in {"index", "delete"}:
        execute("recovery-crash", 83)
        with sqlite3.connect(db) as connection:
            assert connection.execute("""
                SELECT status,pdf_bytes_charge,index_units_charge FROM temporary_documents
            """).fetchone() == (status, pdf_charge, vectors)
    execute("inspect", 0)
    execute("retry", 0)
