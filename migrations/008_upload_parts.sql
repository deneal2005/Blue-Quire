-- A large file can arrive in pieces when the host limits the size of one
-- request. The pieces are joined and removed when the last one is confirmed.
CREATE TABLE upload_parts (
    draft_id TEXT NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
    upload_id TEXT NOT NULL,
    part INTEGER NOT NULL CHECK (part BETWEEN 0 AND 99),
    content BLOB NOT NULL,
    PRIMARY KEY (draft_id, upload_id, part)
);
