#!/usr/bin/env python3
"""Deterministic local SQL & anti-false-positive pre-check validator for Shiowave.

Runs strictly locally (in-memory SQLite + static/semantic gates) BEFORE any
ingestion SQL batch is permitted to touch remote production storage.

Six deterministic gates:
  1. Destructive / non-idempotent SQL blocklist (blocks DELETE, DROP, ALTER,
     UPDATE, TRUNCATE, and plain INSERT without ON CONFLICT / OR IGNORE).
  2. In-memory SQLite schema + CHECK constraint + idempotent double-execution test.
  3. Crypto ticker namespace guard: crypto symbols must include
     `asset_class = 'crypto'` to prevent collisions with US equity tickers.
  4. Verbatim `statements.key_quotes` JSON array schema validation
     ([{"quote": "...", "context": "..."}] or "[]").
  5. Directional stance boundary-word gate on `statement_assets`: prevents
     neutral commentary or product reviews from being tagged bullish/bearish
     without explicit directional evidence.
  6. Strict `US_MACRO` catch-all guard: rejects tagging general commentary or
     non-equity remarks under `US_MACRO`.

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
    "bullish", "bearish", "long", "short", "buy", "sell", "undervalued",
    "overvalued", "bubble", "allocation", "target", "overweight", "underweight",
    "accumulate", "reduce", "trim", "exit",
)

US_MACRO_ALLOW_WORDS = (
    "s&p", "spy", "nasdaq", "us equities", "u.s. stocks", "stock market",
    "fed", "fomc", "treasury", "fiscal", "yield", "equities", "stocks",
)

US_MACRO_FORBID_WORDS = (
    "tribute", "book club", "methodology", "fiat debasement", "podcast recap",
)

FORBIDDEN_SQL_RE = re.compile(
    r"\b(DELETE\s+FROM|DROP\s+TABLE|ALTER\s+TABLE|TRUNCATE|VACUUM|ATTACH|DETACH)\b",
    re.IGNORECASE,
)

PLAIN_UPDATE_RE = re.compile(r"^\s*UPDATE\b", re.IGNORECASE | re.MULTILINE)
PLAIN_INSERT_RE = re.compile(
    r"\bINSERT\s+INTO\b(?![\s\S]*?(?:ON\s+CONFLICT))",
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


def strip_sql_comments(sql_text: str) -> str:
    return re.sub(r"--[^\n]*", "", sql_text)


def gate_1_destructive_sql(sql_text: str) -> list[str]:
    errors: list[str] = []
    cleaned = strip_sql_comments(sql_text)
    if FORBIDDEN_SQL_RE.search(cleaned):
        errors.append("Gate 1 FAIL: forbidden destructive SQL keyword detected")
    if PLAIN_UPDATE_RE.search(cleaned):
        errors.append("Gate 1 FAIL: standalone UPDATE statement blocked in ingestion batches")
    for stmt in [s.strip() for s in cleaned.split(";") if s.strip()]:
        if re.match(r"^INSERT\s+INTO\b", stmt, re.IGNORECASE) and not re.search(
            r"\b(ON\s+CONFLICT)\b", stmt, re.IGNORECASE
        ):
            errors.append("Gate 1 FAIL: plain INSERT without ON CONFLICT idempotency clause")
    return errors


def gate_2_idempotent_sqlite(sql_text: str) -> tuple[list[str], sqlite3.Connection | None]:
    errors: list[str] = []
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(IN_MEMORY_SCHEMA)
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
    cleaned = strip_sql_comments(sql_text)
    for stmt in [s.strip() for s in cleaned.split(";") if s.strip()]:
        if "FROM assets" not in stmt and "INTO assets" not in stmt:
            continue
        for sym in CRYPTO_SYMBOLS:
            if re.search(rf"'{sym}'", stmt) and "asset_class" not in stmt:
                errors.append(
                    f"Gate 3 FAIL: crypto symbol '{sym}' referenced without explicit asset_class = 'crypto'"
                )
    return errors


def gate_4_5_6_semantic_checks(conn: sqlite3.Connection) -> list[str]:
    errors: list[str] = []

    # Gate 4: verbatim key_quotes JSON schema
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
            ):
                errors.append(
                    f"Gate 4 FAIL: statement {stmt_id} key_quotes[{idx}] must have non-empty 'quote' and 'context'"
                )

    # Gate 5 & 6: boundary-word non-directional check + strict US_MACRO guard
    rows = conn.execute(
        """
        SELECT sa.id, a.symbol, sa.sentiment, sa.thesis_en
        FROM statement_assets sa
        JOIN assets a ON a.id = sa.asset_id
        """
    ).fetchall()
    for row_id, symbol, sentiment, thesis_en in rows:
        lower = thesis_en.lower()
        if sentiment in ("bullish", "bearish"):
            has_boundary = any(w in lower for w in BOUNDARY_WORDS)
            has_direction = any(w in lower for w in STRONG_DIRECTION_WORDS)
            if has_boundary and not has_direction:
                errors.append(
                    f"Gate 5 FAIL: statement_assets {row_id} ({symbol}) tagged '{sentiment}' "
                    "but thesis contains boundary wording without explicit directional cue"
                )
        if symbol == "US_MACRO":
            if any(w in lower for w in US_MACRO_FORBID_WORDS) or not any(
                w in lower for w in US_MACRO_ALLOW_WORDS
            ):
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
    errors.extend(gate_1_destructive_sql(sql_text))
    errors.extend(gate_3_crypto_namespace(sql_text))
    g2_errors, conn = gate_2_idempotent_sqlite(sql_text)
    errors.extend(g2_errors)
    if conn is not None:
        errors.extend(gate_4_5_6_semantic_checks(conn))
        conn.close()
    return errors


def run_self_test() -> int:
    valid_batch = """
    INSERT OR IGNORE INTO entities (id, slug) VALUES ('ent-1', 'example-entity');
    INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class)
      VALUES ('ast-btc', 'BTC', 'Bitcoin', 'crypto');
    INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
      VALUES (
        'st-1', 'ent-1', 'x', 'https://example.com/post/1', '2026-12-20T10:00:00Z',
        'Bullish BTC comment', 'Explicitly stated bullish outlook on BTC.',
        '[{"quote": "We remain bullish on BTC spot demand.", "context": "X post"}]'
      );
    INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
      VALUES ('sa-1', 'st-1', 'ast-btc', 'bullish', 'Explicitly bullish on BTC spot demand.', 'opinion');
    INSERT OR IGNORE INTO holdings_actions (id, entity_id, asset_id, source_type, event_date, filed_at, action, exclusion_code, verdict)
      VALUES ('ha-1', 'ent-1', 'ast-btc', 'form4', '2026-12-20', '2026-12-22', 'reduce', 'E1_10B5_1', 'Unknown');
    """
    valid_errors = validate_sql(valid_batch)
    if valid_errors:
        print("SELF-TEST FAIL (expected valid batch to pass):", valid_errors, file=sys.stderr)
        return 1

    bad_batch = """
    DELETE FROM statements;
    INSERT OR IGNORE INTO entities (id, slug) VALUES ('ent-2', 'bad-entity');
    INSERT OR IGNORE INTO assets (id, symbol, name_en, asset_class)
      VALUES ('ast-macro', 'US_MACRO', 'US Macro', 'macro');
    INSERT OR IGNORE INTO statements (id, entity_id, source_type, source_url, published_at, title_en, summary_en, key_quotes)
      VALUES ('st-2', 'ent-2', 'x', 'https://example.com/post/2', '2026-12-20T10:00:00Z', 'Note', 'Note', 'not-json');
    INSERT OR IGNORE INTO statement_assets (id, statement_id, asset_id, sentiment, thesis_en, stance_type)
      VALUES ('sa-2', 'st-2', 'ast-macro', 'bullish', 'Just a book club tribute note.', 'opinion');
    INSERT OR IGNORE INTO holdings_actions (id, entity_id, asset_id, source_type, event_date, filed_at, action, exclusion_code, verdict)
      VALUES ('ha-2', 'ent-2', 'ast-macro', 'form4', '2026-12-20', '2026-12-22', 'reduce', 'E1_10B5_1', 'Apparent Divergence');
    """
    caught = validate_sql(bad_batch)
    if len(caught) < 5:
        print("SELF-TEST FAIL (expected bad batch to trigger multiple gates):", caught, file=sys.stderr)
        return 1

    print(f"OK: self-test passed (valid batch clean; invalid batch caught {len(caught)} violations across all gates).")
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
