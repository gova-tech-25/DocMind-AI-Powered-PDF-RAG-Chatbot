"""R2 temporary SQLite schema. Migration runs inside the R1 transaction."""

STATEMENTS = (
    """CREATE TABLE temporary_documents (
        id TEXT PRIMARY KEY NOT NULL,
        owner_id TEXT NOT NULL REFERENCES anonymous_sessions(owner_id),
        filename TEXT NOT NULL CHECK(length(filename) BETWEEN 1 AND 255),
        storage_ref TEXT NOT NULL UNIQUE,
        file_size INTEGER NOT NULL CHECK(file_size >= 0),
        status TEXT NOT NULL CHECK(status IN ('uploading','processing','ready','error','deleting')),
        page_count INTEGER NOT NULL DEFAULT 0 CHECK(page_count >= 0),
        chunk_count INTEGER NOT NULL DEFAULT 0 CHECK(chunk_count >= 0),
        failure TEXT CHECK(failure IN ('upload','parse','index','cleanup')),
        index_version TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        UNIQUE(owner_id,id)
    )""",
    """CREATE TABLE temporary_conversations (
        id TEXT PRIMARY KEY NOT NULL,
        owner_id TEXT NOT NULL REFERENCES anonymous_sessions(owner_id),
        title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 255),
        provider TEXT,
        system_prompt TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        UNIQUE(owner_id,id)
    )""",
    """CREATE TABLE temporary_messages (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT NOT NULL UNIQUE,
        owner_id TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('user','assistant')),
        content TEXT NOT NULL CHECK(length(content) BETWEEN 1 AND 65536),
        citations TEXT NOT NULL CHECK(length(citations) <= 65536),
        request_id TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        UNIQUE(owner_id,conversation_id,request_id,role),
        FOREIGN KEY(owner_id,conversation_id) REFERENCES temporary_conversations(owner_id,id) ON DELETE CASCADE
    )""",
    """CREATE TABLE temporary_selections (
        owner_id TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        document_id TEXT NOT NULL,
        position INTEGER NOT NULL CHECK(position BETWEEN 0 AND 99),
        PRIMARY KEY(owner_id,conversation_id,position),
        UNIQUE(owner_id,conversation_id,document_id),
        FOREIGN KEY(owner_id,conversation_id) REFERENCES temporary_conversations(owner_id,id) ON DELETE CASCADE,
        FOREIGN KEY(owner_id,document_id) REFERENCES temporary_documents(owner_id,id) ON DELETE CASCADE
    )""",
    "CREATE INDEX temporary_document_list ON temporary_documents(owner_id,id)",
    "CREATE INDEX temporary_document_status ON temporary_documents(owner_id,status,id)",
    "CREATE INDEX temporary_conversation_list ON temporary_conversations(owner_id,id)",
    "CREATE INDEX temporary_message_page ON temporary_messages(owner_id,conversation_id,sequence)",
    "CREATE INDEX temporary_selection_document ON temporary_selections(owner_id,document_id)",
)


def migrate_resources(db):
    for statement in STATEMENTS:
        db.execute(statement)


def migrate_quotas(db):
    db.execute("""ALTER TABLE temporary_documents ADD COLUMN quota_document INTEGER
        NOT NULL DEFAULT 1 CHECK(quota_document IN (0,1))""")
    db.execute("""ALTER TABLE temporary_documents ADD COLUMN pdf_bytes_charge INTEGER
        DEFAULT 0 CHECK(pdf_bytes_charge >= 0)""")
    db.execute("""ALTER TABLE temporary_documents ADD COLUMN text_charge INTEGER
        NOT NULL DEFAULT 0 CHECK(text_charge >= 0)""")
    db.execute("""ALTER TABLE temporary_documents ADD COLUMN index_units_charge INTEGER
        NOT NULL DEFAULT 0 CHECK(index_units_charge >= 0)""")
    # Version 4 had no exact text counts or pending upload sizes. Preserve
    # unknown bytes and conservatively charge pre-existing indexes.
    db.execute("""UPDATE temporary_documents SET
        quota_document=CASE WHEN status='error' AND failure='upload' AND file_size=0 THEN 0 ELSE 1 END,
        pdf_bytes_charge=CASE WHEN status IN ('uploading','deleting') AND file_size=0 THEN NULL
            ELSE file_size END,
        text_charge=CASE WHEN index_version IS NULL THEN 0 ELSE 4000000 END,
        index_units_charge=CASE WHEN index_version IS NULL THEN 0 WHEN status='ready' THEN chunk_count
            ELSE MAX(chunk_count,4096) END""")
    db.execute("""CREATE INDEX temporary_document_quota
        ON temporary_documents(owner_id,id) WHERE quota_document=1""")
