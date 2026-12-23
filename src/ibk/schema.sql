-- Current IBK database schema. This file is applied on startup and is
-- idempotent; there is no migration history or version tracking.

CREATE TABLE IF NOT EXISTS clients (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    iif_date_format TEXT NOT NULL DEFAULT 'YYYY-MM-DD'
                    CHECK (iif_date_format IN ('YYYY-MM-DD', 'MM/DD/YYYY', 'DD/MM/YYYY'))
);

CREATE TABLE IF NOT EXISTS qb_imports (
    id           INTEGER PRIMARY KEY,
    client_id    INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    reference    TEXT NOT NULL,
    file_name    TEXT NOT NULL,
    stored_path  TEXT NOT NULL,
    product      TEXT NOT NULL DEFAULT '',
    version      TEXT NOT NULL DEFAULT '',
    payload      TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'discarded')),
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    applied_at   TEXT
);

CREATE INDEX IF NOT EXISTS qb_imports_client_status ON qb_imports (client_id, status);

CREATE TABLE IF NOT EXISTS qb_list_items (
    id                      INTEGER PRIMARY KEY,
    client_id               INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    kind                    TEXT NOT NULL CHECK (kind IN (
                                'bank_account', 'credit_account', 'expense_account', 'customer',
                                'vendor', 'payment_method', 'tax_code', 'tax_rate')),
    name                    TEXT NOT NULL,
    active                  INTEGER NOT NULL CHECK (active IN (0, 1)),
    detail                  TEXT NOT NULL,
    source_import_id        INTEGER REFERENCES qb_imports(id),
    updated_at              TEXT NOT NULL DEFAULT (datetime('now')),
    imported_at             TEXT,
    exported_at             TEXT,
    default_expense_account TEXT NOT NULL DEFAULT '',
    default_tax_code        TEXT NOT NULL DEFAULT '',
    UNIQUE (client_id, kind, name)
);

CREATE TABLE IF NOT EXISTS statement_keywords (
    id          INTEGER PRIMARY KEY,
    client_id   INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    list_name   TEXT NOT NULL CHECK (list_name IN ('payment', 'return', 'deposit')),
    keyword     TEXT NOT NULL,
    UNIQUE (client_id, list_name, keyword)
);

CREATE TABLE IF NOT EXISTS match_rules (
    id          INTEGER PRIMARY KEY,
    client_id   INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('vendor', 'customer', 'expense_account')),
    pattern     TEXT NOT NULL,
    target      TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (client_id, kind, pattern)
);

CREATE TABLE IF NOT EXISTS match_type_rules (
    id          INTEGER PRIMARY KEY,
    client_id   INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    pattern     TEXT NOT NULL,
    target      TEXT NOT NULL CHECK (target IN ('expense', 'customer_payment', 'deposit', 'transfer')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (client_id, pattern)
);

CREATE TABLE IF NOT EXISTS statements (
    id               INTEGER PRIMARY KEY,
    client_id        INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    reference        TEXT NOT NULL,
    file_name        TEXT NOT NULL,
    stored_path      TEXT NOT NULL,
    account_name     TEXT NOT NULL,
    account_kind     TEXT NOT NULL CHECK (account_kind IN ('bank', 'credit')),
    status           TEXT NOT NULL CHECK (status IN (
                         'pending', 'processing', 'failed', 'analyzed',
                         'reviewed', 'completed', 'cancelled')),
    error            TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
    archived         INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    period_start     TEXT,
    period_end       TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    analyzed_at      TEXT,
    exported_at      TEXT,
    pages_total      INTEGER NOT NULL DEFAULT 0,
    pages_done       INTEGER NOT NULL DEFAULT 0,
    prompt_tokens    INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd         REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS statements_client_status ON statements (client_id, status);

CREATE TABLE IF NOT EXISTS statement_transactions (
    id               INTEGER PRIMARY KEY,
    statement_id     INTEGER NOT NULL REFERENCES statements(id) ON DELETE CASCADE,
    position         INTEGER NOT NULL,
    txn_date         TEXT NOT NULL DEFAULT '',
    description      TEXT NOT NULL DEFAULT '',
    amount_cents     INTEGER,
    cheque_number    TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '',
    txn_type         TEXT NOT NULL CHECK (txn_type IN ('expense', 'customer_payment', 'deposit', 'transfer')),
    direction        TEXT NOT NULL DEFAULT '' CHECK (direction IN ('', 'sending', 'receiving')),
    vendor           TEXT NOT NULL DEFAULT '',
    customer         TEXT NOT NULL DEFAULT '',
    expense_account  TEXT NOT NULL DEFAULT '',
    tax_code         TEXT NOT NULL DEFAULT '',
    transfer_account TEXT NOT NULL DEFAULT '',
    match_note       TEXT NOT NULL DEFAULT '',
    flags            TEXT NOT NULL DEFAULT '[]',
    auto_fields      TEXT NOT NULL DEFAULT '{}',
    confirmed        INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0, 1))
);

CREATE INDEX IF NOT EXISTS statement_transactions_statement ON statement_transactions (statement_id, position);

CREATE TABLE IF NOT EXISTS ai_match_cache (
    client_id   INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    cache_key   TEXT NOT NULL,
    choice_name TEXT,
    confidence  REAL NOT NULL,
    cost_usd    REAL NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (client_id, cache_key)
);

CREATE INDEX IF NOT EXISTS ai_match_cache_client ON ai_match_cache (client_id);
