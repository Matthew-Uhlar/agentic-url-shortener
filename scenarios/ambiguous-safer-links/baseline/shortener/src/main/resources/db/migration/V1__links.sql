-- Short links. The code is the public identifier; id is an internal surrogate key so
-- dependent tables never have to reference the public code.
CREATE TABLE links (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       VARCHAR(7)  NOT NULL,
    url        TEXT        NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT links_code_key UNIQUE (code),
    CONSTRAINT links_code_format CHECK (code ~ '^[0-9A-Za-z]{7}$'),
    CONSTRAINT links_url_length CHECK (char_length(url) BETWEEN 1 AND 2048)
);
