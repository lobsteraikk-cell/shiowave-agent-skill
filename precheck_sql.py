#!/usr/bin/env python3
"""Deterministic local SQL & anti-false-positive pre-check validator for Shiowave.

Runs strictly locally (in-memory SQLite + quote-aware static/semantic gates)
BEFORE any ingestion SQL batch is permitted to touch remote production storage.

Six deterministic gates:
  1. Destructive / non-idempotent / SQLi blocklist (quote- and comment-aware:
     strips `--` and `/* ... */` comments outside literals, splits statements
     on `;` outside quotes, blocks DELETE, DROP, ALTER, TRUNCATE, VACUUM,
     ATTACH, DETACH, PRAGMA, CREATE, REINDEX, REPLACE INTO, INSERT OR REPLACE,
     standalone/same-line/CTE UPDATE, and plain INSERT without ON CONFLICT).
  2. In-memory SQLite schema + CHECK constraint + authorizer sandbox +
     idempotent double-execution proof.
  3. Crypto ticker namespace guard (static + post-execution SQLite check):
     crypto symbols must explicitly carry `asset_class = 'crypto'` to prevent
     collisions with US equity tickers.
  4. Verbatim `statements.key_quotes` JSON array schema validation
     ([{"quote": "...", "context": "..."}] with non-empty quote & context, or "[]").
  5. Directional stance boundary-word gate on `statement_assets` (word-boundary
     matching): prevents neutral commentary or product reviews from being tagged
     bullish/bearish without explicit directional evidence.
  6. Strict `US_MACRO` catch-all guard (case-insensitive symbol + word-boundary
     matching): rejects tagging general commentary or non-equity remarks under
     `US_MACRO`.

Usage:
  python3 precheck_sql.py --self-test
  python3 precheck_sql.py batch.sql [more.sql ...]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

CRYPTO_SYMBOLS = {
    "BTC", "ETH", "SOL", "HYPE", "NEAR", "VVV", "TRX", "ZEC",
    "USDT", "USDC", "USDS", "WBTC", "WLFI", "ENA", "UNI", "PEPE", "SKY",
}

BOUNDARY_WORDS = (
    "neutral", "flat", "drawdown", "product review", "tribute", "book club",
)

STRONG_DIRECTION_WORDS = (
    "bullish", "bearish", "long", "short", "shorting", "buy", "buying", "bought",
    "sell", "selling", "sold", "undervalued", "overvalued", "bubble",
    "allocation", "target", "overweight", "underweight", "accumulate",
    "accumulating", "reduce", "reducing", "trim", "trimming", "exit", "exiting",
)

US_MACRO_ALLOW_WORDS = (
    "s&p", "spy", "nasdaq", "us equities", "u.s. stocks", "us stocks",
    "stock market", "fed", "federal reserve", "fomc", "treasury", "fiscal",
    "yield", "yields", "equities", "stocks",
)

US_MACRO_FORBID_WORDS = (
    "tribute", "book club", "methodology", "fiat debasement", "podcast recap",
)


def _compile_word_patterns(phrases: tuple[str, ...]) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for phrase in phrases:
        escaped = re.escape(phrase)
        prefix = r"(?<!\w)" if phrase[0].isalnum() else ""
        suffix = r"(?!\w)" if phrase[-1].isalnum() else ""
        patterns.append(re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE))
    return patterns


BOUNDARY_PATTERNS = _compile_word_patterns(BOUNDARY_WORDS)
DIRECTION_PATTERNS = _compile_word_patterns(STRONG_DIRECTION_WORDS)
US_MACRO_ALLOW_PATTERNS = _compile_word_patterns(US_MACRO_ALLOW_WORDS)
US_MACRO_FORBID_PATTERNS = _compile_word_patterns(US_MACRO_FORBID_WORDS)

FORBIDDEN_KEYWORD_RE = re.compile(
    r"\b("
    r"DELETE|DROP|ALTER|TRUNCATE|VACUUM|ATTACH|DETACH|PRAGMA|REINDEX|"
    r"ANALYZE|CREATE|SAVEPOINT|ROLLBACK|RELEASE|BEGIN|COMMIT"
    r")\b",
    re.IGNORECASE,
)

FORBIDDEN_INSERT_CONFLICT_RE = re.compile(
    r"\b(?:INSERT\s+OR\s+(?:REPLACE|ABORT|FAIL|ROLLBACK)|REPLACE\s+INTO)\b",
    re.IGNORECASE,
)

ON_CONFLICT_DO_UPDATE_RE = re.compile(
    r"\bON\s+CONFLICT\b[\s\S]*?\bDO\s+UPDATE\b",
    re.IGNORECASE,
)

ASSETS_REF_RE = re.compile(
    r"\b(?:FROM|JOIN|INTO)\s+[\"`\[]?assets[\"`\]]?\b",
    re.IGNORECASE,
)

ASSET_CLASS_CRYPTO_RE = re.compile(
    r"\basset_class\b[\s\S]*?'crypto'|'crypto'[\s\S]*?\basset_class\b",
    re.IGNORECASE,
)

IN_MEMORY_SCHEMA = """
CREATE TABLE entities (
  id TEXT PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE
);
CREATE TABLE assets (
  id TEXT PRIMARY KEY,
  symbol TEXT NOT NULL,
  name_en TEXT NOT NULL,
  asset_class TEXT NOT NULL CHECK (asset_class IN ('us_stock', 'hk_stock', 'crypto', 'macro', 'other')),
  UNIQUE(symbol, asset_class)
);
CREATE TABLE statements (
  id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL,
  source_url TEXT NOT NULL UNIQUE,
  published_at TEXT NOT NULL,
  title_en TEXT NOT NULL,
  summary_en TEXT NOT NULL,
  key_quotes TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE statement_assets (
  id TEXT PRIMARY KEY,
  statement_id TEXT NOT NULL REFERENCES statements(id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
  sentiment TEXT NOT NULL CHECK (sentiment IN ('bullish', 'bearish', 'neutral', 'mixed')),
  thesis_en TEXT NOT NULL,
  stance_type TEXT NOT NULL DEFAULT 'opinion' CHECK (stance_type IN ('opinion', 'position')),
  UNIQUE(statement_id, asset_id)
);
CREATE TABLE holdings_actions (
  id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL CHECK (source_type IN ('13f', '13d', '13g', 'form4', 'onchain')),
  event_date TEXT NOT NULL,
  filed_at TEXT,
  action TEXT NOT NULL CHECK (action IN ('new', 'add', 'reduce', 'exit', 'hold', 'transfer_in', 'transfer_out')),
  exclusion_code TEXT CHECK (exclusion_code IS NULL OR exclusion_code IN (
    'E1_10B5_1', 'E2_TAX_OPTION_GIFT', 'E3_DEFI_LOCKUP',
    'E4_CEX_HOTWALLET', 'E5_OTC_MM_NEUTRAL', 'E6_UNVERIFIED_RUMOR'
  )),
  verdict TEXT NOT NULL DEFAULT 'Unknown' CHECK (verdict IN ('Aligned', 'Apparent Divergence', 'Unknown'))
);
"""

BLOCKED_SQLITE_ACTIONS = {
    sqlite3.SQLITE_ATTACH,
    sqlite3.SQLITE_DETACH,
    sqlite3.SQLITE_PRAGMA,
    sqlite3.SQLITE_ALTER_TABLE,
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_CREATE_TABLE,
    sqlite3.SQLITE_CREATE_TEMP_INDEX,
    sqlite3.SQLITE_CREATE_TEMP_TABLE,
    sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
    sqlite3.SQLITE_CREATE_TEMP_VIEW,
    sqlite3.SQLITE_CREATE_TRIGGER,
    sqlite3.SQLITE_CREATE_VIEW,
    sqlite3.SQLITE_CREATE_VTABLE,
    sqlite3.SQLITE_DROP_INDEX,
    sqlite3.SQLITE_DROP_TABLE,
    sqlite3.SQLITE_DROP_TEMP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_TABLE,
    sqlite3.SQLITE_DROP_TEMP_TRIGGER,
    sqlite3.SQLITE_DROP_TEMP_VIEW,
    sqlite3.SQLITE_DROP_TRIGGER,
    sqlite3.SQLITE_DROP_VIEW,
    sqlite3.SQLITE_DROP_VTABLE,
    sqlite3.SQLITE_REINDEX,
    sqlite3.SQLITE_ANALYZE,
    sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_TRANSACTION,
}


class SQLParseError(ValueError):
    """Raised when SQL contains unterminated comments or string literals."""


def strip_sql_comments(sql_text: str) -> str:
    """Strip `--` and `/* ... */` comments outside quoted strings/identifiers."""
    out: list[str] = []
    i = 0
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            closed = False
            while i < n:
                c = sql_text[i]
                out.append(c)
                i += 1
                if c == quote:
                    if i < n and sql_text[i] == quote:
                        out.append(sql_text[i])
                        i += 1
                    else:
                        closed = True
                        break
            if not closed:
                raise SQLParseError(f"Unterminated {quote}-quoted literal")
        elif ch == "-" and i + 1 < n and sql_text[i + 1] == "-":
            i += 2
            while i < n and sql_text[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and sql_text[i + 1] == "*":
            i += 2
            closed = False
            while i + 1 < n:
                if sql_text[i] == "*" and sql_text[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                i += 1
            if not closed:
                raise SQLParseError("Unterminated /* block comment")
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def split_sql_statements(cleaned_sql: str) -> list[str]:
    """Split SQL text into statements on semicolons outside quoted strings/identifiers."""
    stmts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(cleaned_sql)
    while i < n:
        ch = cleaned_sql[i]
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            while i < n:
                c = cleaned_sql[i]
                buf.append(c)
                i += 1
                if c == quote:
                    if i < n and cleaned_sql[i] == quote:
                        buf.append(cleaned_sql[i])
                        i += 1
                    else:
                        break
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def mask_sql_string_literals(stmt: str) -> str:
    """Replace single-quoted string literal contents with empty strings for keyword checks."""
    out: list[str] = []
    i = 0
    n = len(stmt)
    while i < n:
        ch = stmt[i]
        if ch == "'":
            out.append("''")
            i += 1
            while i < n:
                if stmt[i] == "'":
                    if i + 1 < n and stmt[i + 1] == "'":
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _sqlite_authorizer(
    action: int,
    _arg1: str | None,
    _arg2: str | None,
    _dbname: str | None,
    _source: str | None,
) -> int:
    if action in BLOCKED_SQLITE_ACTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def gate_1_destructive_sql(sql_text: str) -> list[str]:
    errors: list[str] = []
    try:
        cleaned = strip_sql_comments(sql_text)
    except SQLParseError as exc:
        return [f"Gate 1 FAIL: malformed SQL syntax ({exc})"]

    for stmt in split_sql_statements(cleaned):
        masked = mask_sql_string_literals(stmt)

        kw_match = FORBIDDEN_KEYWORD_RE.search(masked)
        if kw_match:
            errors.append(
                f"Gate 1 FAIL: forbidden destructive/admin SQL keyword '{kw_match.group(1).upper()}' detected"
            )

        if FORBIDDEN_INSERT_CONFLICT_RE.search(masked):
            errors.append(
                "Gate 1 FAIL: non-idempotent INSERT OR REPLACE/ABORT/FAIL/ROLLBACK or REPLACE INTO blocked"
            )

        # Allow UPDATE only inside ON CONFLICT ... DO UPDATE; block standalone / CTE / same-line UPDATE.
        without_upsert = ON_CONFLICT_DO_UPDATE_RE.sub("ON CONFLICT DO_UPSERT", masked)
        if re.search(r"\bUPDATE\b", without_upsert, re.IGNORECASE):
            errors.append("Gate 1 FAIL: standalone UPDATE statement blocked in ingestion batches")

        if re.match(r"^(?:WITH\b[\s\S]*?)?\bINSERT\s+INTO\b", masked, re.IGNORECASE):
            if not re.search(r"\bON\s+CONFLICT\b", masked, re.IGNORECASE):
                errors.append("Gate 1 FAIL: plain INSERT without ON CONFLICT idempotency clause")
        elif not re.match(
            r"^(?:WITH\b[\s\S]*?)?\bINSERT\s+OR\s+IGNORE\s+INTO\b",
            masked,
            re.IGNORECASE,
        ):
            if not kw_match and not FORBIDDEN_INSERT_CONFLICT_RE.search(masked) and not re.search(
                r"\bUPDATE\b", without_upsert, re.IGNORECASE
            ):
                errors.append(
                    "Gate 1 FAIL: only idempotent INSERT OR IGNORE or INSERT ... ON CONFLICT statements are permitted"
                )

    return errors


def gate_2_idempotent_sqlite(sql_text: str) -> tuple[list[str], sqlite3.Connection | None]:
    errors: list[str] = []
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(IN_MEMORY_SCHEMA)
    conn.set_authorizer(_sqlite_authorizer)
    try:
        conn.executescript(sql_text)
        conn.executescript(sql_text)  # Double-execution idempotency proof
    except sqlite3.Error as exc:
        errors.append(f"Gate 2 FAIL: in-memory SQLite execution/idempotency error: {exc}")
        conn.close()
        return errors, None
    return errors, conn


def gate_3_crypto_namespace(sql_text: str) -> list[str]:
    errors: list[str] = []
    try:
        cleaned = strip_sql_comments(sql_text)
    except SQLParseError:
        return errors  # Already reported by Gate 1

    for stmt in split_sql_statements(cleaned):
        masked = mask_sql_string_literals(stmt)
        if not ASSETS_REF_RE.search(masked):
            continue
        for sym in sorted(CRYPTO_SYMBOLS):
            if re.search(rf"'{sym}'", stmt, re.IGNORECASE):
                if not ASSET_CLASS_CRYPTO_RE.search(stmt):
                    errors.append(
                        f"Gate 3 FAIL: crypto symbol '{sym}' referenced without explicit asset_class = 'crypto'"
                    )
    return errors


def gate_4_5_6_semantic_checks(conn: sqlite3.Connection) -> list[str]:
    errors: list[str] = []

    # Gate 3 post-execution verification: enforce crypto asset_class in actual rows
    for asset_id, symbol, asset_class in conn.execute("SELECT id, symbol, asset_class FROM assets"):
        if symbol.upper() in CRYPTO_SYMBOLS and asset_class != "crypto":
            errors.append(
                f"Gate 3 FAIL: asset {asset_id} ({symbol}) inserted with asset_class='{asset_class}' instead of 'crypto'"
            )

    # Gate 4: verbatim key_quotes JSON schema (both quote and context must be non-empty strings)
    for stmt_id, raw_quotes in conn.execute("SELECT id, key_quotes FROM statements"):
        try:
            parsed = json.loads(raw_quotes)
        except json.JSONDecodeError as exc:
            errors.append(f"Gate 4 FAIL: statement {stmt_id} key_quotes is invalid JSON: {exc}")
            continue
        if not isinstance(parsed, list):
            errors.append(f"Gate 4 FAIL: statement {stmt_id} key_quotes must be a JSON array")
            continue
        for idx, item in enumerate(parsed):
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("quote"), str)
                or not item["quote"].strip()
                or not isinstance(item.get("context"), str)
                or not item["context"].strip()
            ):
                errors.append(
                    f"Gate 4 FAIL: statement {stmt_id} key_quotes[{idx}] must have non-empty 'quote' and 'context'"
                )

    # Gate 5 & 6: word-boundary non-directional check + strict case-insensitive US_MACRO guard
    rows = conn.execute(
        """
        SELECT sa.id, a.symbol, sa.sentiment, sa.thesis_en
        FROM statement_assets sa
        JOIN assets a ON a.id = sa.asset_id
        """
    ).fetchall()
    for row_id, symbol, sentiment, thesis_en in rows:
        if sentiment in ("bullish", "bearish"):
            has_boundary = any(p.search(thesis_en) for p in BOUNDARY_PATTERNS)
            has_direction = any(p.search(thesis_en) for p in DIRECTION_PATTERNS)
            if has_boundary and not has_direction:
                errors.append(
                    f"Gate 5 FAIL: statement_assets {row_id} ({symbol}) tagged '{sentiment}' "
                    "but thesis contains boundary wording without explicit directional cue"
                )
        if symbol.upper() == "US_MACRO":
            has_forbid = any(p.search(thesis_en) for p in US_MACRO_FORBID_PATTERNS)
            has_allow = any(p.search(thesis_en) for p in US_MACRO_ALLOW_PATTERNS)
            if has_forbid or not has_allow:
                errors.append(
                    f"Gate 6 FAIL: statement_assets {row_id} misuses US_MACRO catch-all without US equity/Fed context"
                )

    # Tri-state hard gate check: excluded actions must resolve to Unknown
    bad_verdicts = conn.execute(
        """
        SELECT id, exclusion_code, verdict
        FROM holdings_actions
        WHERE exclusion_code IS NOT NULL AND verdict != 'Unknown'
        """
    ).fetchall()
    for act_id, exc_code, verdict in bad_verdicts:
        errors.append(
            f"Hard Gate FAIL: action {act_id} triggered {exc_code} but resolved to '{verdict}' instead of 'Unknown'"
        )

    return errors


def validate_sql(sql_text: str) -> list[str]:
    errors: list[str] = []
    g1_errors = gate_1_destructive_sql(sql_text)
    errors.extend(g1_errors)
    errors.extend(gate_3_crypto_namespace(sql_text))
    g2_errors, conn = gate_2_idempotent_sqlite(sql_text)
    errors.extend(g2_errors)
    if conn is not None:
        errors.extend(gate_4_5_6_semantic_checks(conn))
        conn.close()
    return errors


def run_self_test() -> int:
    tests: list[tuple[str, str, bool, str]] = [
        # (name, sql, should_pass, expected_error_substring)
        (
            "valid_batch_with_semicolon_and_keywords_in_strings",
            """
            -- Leading line comment
            /* Block comment before valid batch */
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('ent-1', 'example-entity');
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class)
              VALUES ('ast-btc', 'BTC', 'Bitcoin', 'crypto');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES (
                'st-1', 'ent-1', 'x', 'https://example.com/post/1?a=1;b=2', '2026-12-20T10:00:00Z',
                'Bullish BTC update; not a DROP TABLE', 'Inflation cools; explicitly bullish on BTC.',
                '[{"quote": "We remain bullish on BTC spot demand; inflation is easing.", "context": "X post"}]'
              );
            INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
              VALUES ('sa-1', 'st-1', 'ast-btc', 'bullish', 'Inflation easing; explicitly bullish on BTC spot demand.', 'opinion');
            INSERT OR IGNORE INTO holdings_actions (id, entity_id, asset_id, source_type, event_date, filed_at, action, exclusion_code, verdict)
              VALUES ('ha-1', 'ent-1', 'ast-btc', 'form4', '2026-12-20', '2026-12-22', 'reduce', 'E1_10B5_1', 'Unknown');
            """,
            True,
            "",
        ),
        (
            "valid_insert_on_conflict_do_nothing",
            """
            INSERT INTO entities (id, slug) VALUES ('ent-oc', 'on-conflict-entity')
              ON CONFLICT(id) DO NOTHING;
            """,
            True,
            "",
        ),
        (
            "valid_us_macro_with_fed_context",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('ent-m', 'macro-entity');
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class)
              VALUES ('ast-m', 'US_MACRO', 'US Macro', 'macro');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES ('st-m', 'ent-m', 'x', 'https://example.com/m/1', '2026-12-20T10:00:00Z', 'Fed', 'Fed note', '[]');
            INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
              VALUES ('sa-m', 'st-m', 'ast-m', 'bearish', 'Expects Fed tightening to pressure S&P 500 yields.', 'opinion');
            """,
            True,
            "",
        ),
        (
            "gate1_block_comment_sqli_delete",
            "/* harmless */ DELETE /* sneak */ FROM statements;",
            False,
            "Gate 1 FAIL",
        ),
        (
            "gate1_same_line_update_sqli",
            "INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1'); UPDATE entities SET slug='pwn';",
            False,
            "standalone UPDATE",
        ),
        (
            "gate1_insert_or_replace_blocked",
            "INSERT OR REPLACE INTO entities (id, slug) VALUES ('e1', 's1');",
            False,
            "INSERT OR REPLACE",
        ),
        (
            "gate1_replace_into_blocked",
            "REPLACE INTO entities (id, slug) VALUES ('e1', 's1');",
            False,
            "REPLACE INTO",
        ),
        (
            "gate1_pragma_blocked",
            "PRAGMA foreign_keys = OFF;",
            False,
            "PRAGMA",
        ),
        (
            "gate1_attach_blocked",
            "ATTACH DATABASE '/tmp/pwn.db' AS pwn;",
            False,
            "ATTACH",
        ),
        (
            "gate1_drop_index_blocked",
            "DROP INDEX IF EXISTS idx_fake;",
            False,
            "DROP",
        ),
        (
            "gate1_plain_insert_without_on_conflict",
            "INSERT INTO entities (id, slug) VALUES ('e1', 's1');",
            False,
            "ON CONFLICT",
        ),
        (
            "gate1_unterminated_block_comment",
            "/* unclosed comment INSERT OR IGNORE INTO entities VALUES ('e1', 's1');",
            False,
            "Unterminated /* block comment",
        ),
        (
            "gate1_cte_update_blocked",
            "WITH x AS (SELECT 1) UPDATE entities SET slug='x';",
            False,
            "standalone UPDATE",
        ),
        (
            "gate2_check_constraint_violation",
            """
            INSERT INTO entities (id, slug) VALUES ('e1', 's1') ON CONFLICT(id) DO NOTHING;
            INSERT INTO assets (id, symbol, name_en, asset_class)
              VALUES ('a1', 'COIN', 'Coinbase', 'invalid_class') ON CONFLICT(id) DO NOTHING;
            """,
            False,
            "Gate 2 FAIL",
        ),
        (
            "gate3_crypto_wrong_asset_class",
            """
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class)
              VALUES ('ast-eth', 'ETH', 'Ethereum', 'us_stock');
            """,
            False,
            "Gate 3 FAIL",
        ),
        (
            "gate3_lowercase_crypto_missing_class",
            """
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class)
              VALUES ('ast-sol', 'sol', 'Solana', 'other');
            """,
            False,
            "Gate 3 FAIL",
        ),
        (
            "gate4_invalid_json_key_quotes",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES ('st-bad', 'e1', 'x', 'https://example.com/bad', '2026-12-20T10:00:00Z', 'T', 'S', 'not-json');
            """,
            False,
            "Gate 4 FAIL",
        ),
        (
            "gate4_empty_context_rejected",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES ('st-ctx', 'e1', 'x', 'https://example.com/ctx', '2026-12-20T10:00:00Z', 'T', 'S', '[{"quote": "Valid quote", "context": "   "}]');
            """,
            False,
            "Gate 4 FAIL",
        ),
        (
            "gate5_boundary_word_not_bypassed_by_shortly_or_along",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1');
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class) VALUES ('a1', 'BTC', 'Bitcoin', 'crypto');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES ('st-1', 'e1', 'x', 'https://example.com/g5', '2026-12-20T10:00:00Z', 'T', 'S', '[]');
            INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
              VALUES ('sa-1', 'st-1', 'a1', 'bullish', 'Book club tribute coming along shortly.', 'opinion');
            """,
            False,
            "Gate 5 FAIL",
        ),
        (
            "gate6_lowercase_us_macro_forbid_word",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1');
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class) VALUES ('a1', 'us_macro', 'US Macro', 'macro');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES ('st-1', 'e1', 'x', 'https://example.com/g6a', '2026-12-20T10:00:00Z', 'T', 'S', '[]');
            INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
              VALUES ('sa-1', 'st-1', 'a1', 'bearish', 'Podcast recap about Fed policy and fiat debasement.', 'opinion');
            """,
            False,
            "Gate 6 FAIL",
        ),
        (
            "gate6_us_macro_word_boundary_no_fed_substring_spoof",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1');
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class) VALUES ('a1', 'US_MACRO', 'US Macro', 'macro');
            INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
              VALUES ('st-1', 'e1', 'x', 'https://example.com/g6b', '2026-12-20T10:00:00Z', 'T', 'S', '[]');
            INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
              VALUES ('sa-1', 'st-1', 'a1', 'neutral', 'General commentary on confederate history and fedback loops.', 'opinion');
            """,
            False,
            "Gate 6 FAIL",
        ),
        (
            "hard_gate_excluded_action_must_be_unknown",
            """
            INSERT OR IGNORE INTO entities (id, slug) VALUES ('e1', 's1');
            INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class) VALUES ('a1', 'BTC', 'Bitcoin', 'crypto');
            INSERT OR IGNORE INTO holdings_actions (id, entity_id, asset_id, source_type, event_date, filed_at, action, exclusion_code, verdict)
              VALUES ('ha-bad', 'e1', 'a1', 'form4', '2026-12-20', '2026-12-22', 'reduce', 'E1_10B5_1', 'Apparent Divergence');
            """,
            False,
            "Hard Gate FAIL",
        ),
    ]

    failed = 0
    for name, sql, should_pass, expected_sub in tests:
        errs = validate_sql(sql)
        if should_pass and errs:
            print(f"SELF-TEST FAIL [{name}]: expected pass, got {errs}", file=sys.stderr)
            failed += 1
        elif not should_pass:
            if not errs:
                print(f"SELF-TEST FAIL [{name}]: expected failure containing '{expected_sub}', got PASS", file=sys.stderr)
                failed += 1
            elif expected_sub and not any(expected_sub in e for e in errs):
                print(
                    f"SELF-TEST FAIL [{name}]: expected '{expected_sub}', got {errs}",
                    file=sys.stderr,
                )
                failed += 1

    if failed:
        print(f"SELF-TEST FAILED: {failed}/{len(tests)} case(s) failed.", file=sys.stderr)
        return 1

    print(f"OK: self-test passed ({len(tests)}/{len(tests)} cases across all 6 gates + hard gate).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Shiowave deterministic SQL pre-check validator.")
    parser.add_argument("files", nargs="*", type=Path, help="SQL batch file(s) to validate")
    parser.add_argument("--self-test", action="store_true", help="Run built-in pass/fail gate tests")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()
    if not args.files:
        parser.error("Provide at least one SQL file or pass --self-test")

    all_errors: list[str] = []
    for path in args.files:
        for err in validate_sql(path.read_text(encoding="utf-8")):
            all_errors.append(f"{path}: {err}")

    if all_errors:
        for err in all_errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1

    print(f"OK: {len(args.files)} SQL batch file(s) passed all 6 deterministic pre-check gates.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
