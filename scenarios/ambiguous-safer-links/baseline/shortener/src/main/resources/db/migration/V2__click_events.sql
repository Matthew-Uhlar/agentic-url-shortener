-- Click analytics (stage 2). One row per recorded click on a successful redirect.
-- Deliberately minimal: which link, when (UTC), and the referrer's host only. No referrer
-- path or query, no user agent, no client IP: nothing here identifies a person.
CREATE TABLE click_event (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    link_id       BIGINT       NOT NULL REFERENCES links (id),
    occurred_at   TIMESTAMPTZ  NOT NULL,
    referrer_host VARCHAR(255)
);

-- Serves both per-link aggregates (count, max) and the per-day window scan.
CREATE INDEX click_event_link_time ON click_event (link_id, occurred_at);
