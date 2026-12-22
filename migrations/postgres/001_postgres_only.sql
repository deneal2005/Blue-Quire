-- What SQLite and the local disk provide by themselves. Runs after the shared
-- migrations, and only on PostgreSQL.
CREATE UNIQUE INDEX users_email_idx ON users(lower(email));
ALTER TABLE print_jobs ADD COLUMN seq BIGINT GENERATED ALWAYS AS IDENTITY;

-- Private customer files, kept in the database because the web server has no
-- lasting disk of its own.
CREATE TABLE document_files (
    shop_id TEXT COLLATE "C" NOT NULL,
    name TEXT COLLATE "C" NOT NULL,
    content BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (shop_id, name)
);
ALTER TABLE document_files ALTER COLUMN content SET STORAGE EXTERNAL;

-- Attempt limits shared by every running copy of the server. Keys are hashed.
CREATE TABLE rate_limits (
    bucket TEXT COLLATE "C" PRIMARY KEY,
    attempts BIGINT NOT NULL,
    ends_at TIMESTAMPTZ NOT NULL
);

CREATE FUNCTION json_valid(value TEXT) RETURNS BOOLEAN IMMUTABLE LANGUAGE sql AS $$ SELECT value IS JSON $$;
CREATE FUNCTION json_extract(value TEXT, path TEXT) RETURNS TEXT IMMUTABLE LANGUAGE sql
    AS $$ SELECT jsonb_path_query_first(value::jsonb, path::jsonpath) #>> '{}' $$;
CREATE FUNCTION date(value TEXT, shift TEXT, more TEXT) RETURNS TEXT STABLE LANGUAGE sql
    AS $$ SELECT to_char((value::timestamptz AT TIME ZONE 'UTC') + shift::interval + more::interval, 'YYYY-MM-DD') $$;
CREATE FUNCTION printf(layout TEXT, value NUMERIC) RETURNS TEXT IMMUTABLE LANGUAGE sql
    AS $$ SELECT CASE layout WHEN '%.2f' THEN to_char(value, 'FM999999999999990.00') END $$;
