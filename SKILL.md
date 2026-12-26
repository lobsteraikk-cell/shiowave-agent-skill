# Shiowave S6 — Agent Skill & Verification Methodology

## Scope

Shiowave S6 is a read-only cross-ledger research terminal aligning primary-source verbatim executive statements, SEC EDGAR filings (Form 4, Form 4/A, Form 8-K), and attributed on-chain activity across a fixed catalog of 47 pure-crypto entities (Categories A, B, C, and D; 34 with `status: live`). The current snapshot holds 1,477 facts. Runtime serving uses compile-time bundled static JSON snapshots with zero live database bindings (`d1_bindings: 0`) and zero runtime outbound network calls.

---

## Read-Only API Quick Reference

Base URL: `https://demo.shiowavelab.com` (local dev: `http://127.0.0.1:8787`). All endpoints support `GET`, `HEAD`, and `OPTIONS` only (`POST`/`PUT`/`PATCH`/`DELETE` return `405 Method Not Allowed`), with `Cache-Control: public, max-age=300, s-maxage=3600` and a deterministic snapshot `ETag` derived from the snapshot fingerprint, canonical route + query, and payload length (`If-None-Match` -> `304 Not Modified`; exposed to browsers via `Access-Control-Expose-Headers: ETag`). Every API response carries `Link: </openapi.json>; rel="service-desc"`.

| Endpoint | Query Parameters | Purpose & Key Returned Fields |
| --- | --- | --- |
| `GET /llms.txt` | none | Concise `llmstxt.org` entry document (`text/plain; charset=utf-8`) with live snapshot counts, API quick links, pagination guidance, and anti-hallucination rules |
| `GET /llms-full.txt` | none | Complete single-fetch plain-text reference (`text/plain; charset=utf-8`): live snapshot stats, every endpoint and parameter, enum tables, response field reference, `E1`–`E6` definitions with current hit counts, tri-state hard gate, and anti-hallucination rules |
| `GET /health` | none | Health check, `snapshot_at`, `d1_bindings: 0`, `entities_total`, `live_entities_total`, `facts_total`, `assets_total`, `price_series_total`, `manual_audit_covers_current_snapshot`, `openapi_url`, `llms_url`, `llms_full_url`, `skill_url`, and `endpoints` discovery map |
| `GET /openapi.json` | none | OpenAPI 3.1 description generated from the same parameter definitions used for validation (every parameter, enum, and response schema) |
| `GET /api/v1/facts` | `entity`, `ticker`, `asset`, `verdict`, `has_statement`, `has_exclusions`, `has_sec_filing`, `has_onchain`, `since`, `until`, `id`, `source`, `code`, `form_type`, `exclusion`, `limit`, `offset`, `compact` | Cross-ledger facts sorted by (`event_date` desc, `id` asc) with `event_date`, `verdict`, `verdict_reasons`, `statement`, `sec_filing`, `onchain`, `exclusions`, `asset_symbols`, `wallet_confidence`, `filing_lag_days`. Page metadata: `total`, `returned`, `offset`, `limit`, `next_offset`, `projection`, `applied_filters` (plus `missing_ids` with `?id=`) |
| `GET /api/v1/entities` | `status`, `category`, `search`, `has_facts` | 47 pure-crypto entity catalog (`slug`, `name`, `ticker`, `cik`, `bsc_token_symbol`, `ondo_url`, `wallet_confidence_tier`, `wallet_references`) with per-entity `facts_count`, `statements_count`, `actions_count`, `clean_actions_count`, `aligned_count`, `denoised_count`, `latest_event_date` |
| `GET /api/v1/assets` | `category`, `search` | 50 pure-crypto assets (43 with real daily price series, including Ondo BSC anchors `TSLA` and `NVDA`) with `asset_class` (`crypto_equity`\|`dat`\|`token`\|`stablecoin`), `facts_count`, `statements_count`, `actions_count`, `aligned_count`, `denoised_count`, `has_price_series`, 1Y metrics |
| `GET /api/v1/prices` | `symbol`, `range` (`1M`\|`3M`\|`6M`\|`1Y`\|`2Y`) | Real USD daily close series for 43 symbols (`series: [{ time, close }]`, `latest_price`, `change_pct`, `high`, `low`, `source`); omit `symbol` to list all available symbols (`404` if no series, `400` if bad range) |
| `GET /api/v1/quality` | none | `total_facts`, `exclusion_counts` (`E1`–`E6`), `unknown_ratio`, and `manual_audit` scorecard (`sampled_count`, `false_positive_rate`, `status`, `snapshot_at`, `audit_covers_current_snapshot`, `strata_breakdown`) |

### Facts Query Parameters

- `entity` (exact slug), `ticker` (ticker or Ondo BSC symbol, optional `$`), `asset` (symbol inside `asset_symbols`): case-insensitive exact matches.
- `verdict`: `Aligned` \| `Apparent Divergence` \| `Unknown` (case-insensitive; `apparent_divergence` accepted).
- `has_statement`, `has_exclusions`, `has_sec_filing`, `has_onchain`: `true|false`.
- `since`, `until`: inclusive `YYYY-MM-DD` bounds on `event_date`; `since` must be on or before `until`.
- `id`: comma list of fact IDs (max 100) for citation permalinks; IDs absent from the snapshot are listed in `missing_ids`.
- `source`: comma list of `sec|onchain|statement`; matches facts carrying ANY listed record type.
- `code`: comma list of `sec_filing.transaction_code` (e.g. `P`, `S`, `M`, `F`, `BTC_PURCHASE`).
- `form_type`: comma list of `sec_filing.form_type` (e.g. `4`, `4/A`, `8-K`).
- `exclusion`: comma list of `E1_10B5_1`, `E2_TAX_OPTION_GIFT`, `E3_DEFI_LOCKUP`, `E4_CEX_HOTWALLET`, `E5_OTC_MM_NEUTRAL`, `E6_UNVERIFIED_RUMOR` (short forms `E1`..`E6` accepted); matches facts hitting ANY listed rule.
- `limit` (`1..1000`, capped) and `offset` (non-negative, default `0`).
- `compact`: `true|false` (default `false`; any other value returns `400`). See Token-Saving Compact Projection below.

### Token-Saving Compact Projection

`compact=true` returns the same page (same `total`, order, `next_offset`, and `applied_filters`) with `projection: "compact"`, omitting only per-item `snapshot_at` (use the page-level value) and `exclusions[].evidence_note` (`rule_id` and `raw_code` remain). `statement.quote_verbatim`, every primary URL, `sec_filing`, `onchain`, `verdict`, and `verdict_reasons` are returned verbatim, so quotes stay citable byte-for-byte. Re-fetch with `compact=false` or `?id=<fact_id>` when you need the evidence note text.

### Form 4 Provenance Fields

On Form 4 and Form 4/A records, `sec_filing` also carries `accession_number` (e.g. `0001876042-26-000333`), `reporting_owner` (name as filed), `officer_title` (as filed, or `null` when the reporting owner is not an officer), and `security_title` (e.g. `Class A Common Stock`). These fields are absent on Form 8-K records.

### Pagination

Request `limit=50` and follow `next_offset`: pass it back as `offset` until `next_offset` is `null`. `total` always reports every match before slicing, so `returned < total` means more pages exist. Omitting `limit` returns every match from `offset` in one response; avoid that for broad queries (the snapshot holds 1,477 facts).

### Strict Validation

Unknown query parameters on any `/api/v1/*` endpoint, and invalid enum, boolean, date, or integer values, return `400` JSON with `error`, `hint`, `parameter`, `valid_parameters`, and (for enums) `valid_values` / `invalid_values`. Fix the request instead of retrying it unchanged.

### Ready-to-Run `curl` Examples

```bash
# 1. Discover snapshot counts and endpoint parameters (or fetch /openapi.json, or /llms-full.txt for the complete plain-text reference)
curl -sS "https://demo.shiowavelab.com/health" | jq .
curl -sS "https://demo.shiowavelab.com/llms-full.txt"

# 2. Answer "what did Coinbase executives say, what did they file, and why was it denoised?" (compact=true saves tokens; quotes stay verbatim)
curl -sS "https://demo.shiowavelab.com/api/v1/facts?entity=coinbase&has_statement=true&compact=true&limit=10" | jq '.items[] | {id, verdict, verdict_reasons, statement, sec_filing, exclusions}'

# 2b. Form 4 insider records with accession number, reporting owner, officer title, and security title
curl -sS "https://demo.shiowavelab.com/api/v1/facts?entity=coinbase&form_type=4&compact=true&limit=5" | jq '.items[].sec_filing | {accession_number, reporting_owner, officer_title, security_title, transaction_code, shares, edgar_url}'

# 3. Page through every Strategy record 50 at a time (repeat with offset=<next_offset> until null)
curl -sS "https://demo.shiowavelab.com/api/v1/facts?entity=strategy&limit=50&offset=0" | jq '{total, returned, next_offset}'

# 4. Clean (non-excluded) open-market Form 4 purchases since 2026-01-01
curl -sS "https://demo.shiowavelab.com/api/v1/facts?code=P&has_exclusions=false&since=2026-01-01&limit=50" | jq '.items[] | {id, entity_slug, event_date, sec_filing}'

# 5. Inspect all verified facts mentioning or transacting BTC
curl -sS "https://demo.shiowavelab.com/api/v1/facts?asset=BTC&limit=5" | jq '.items[] | {id, entity_slug, verdict, asset_symbols, sec_filing, statement}'

# 6. Re-fetch exact facts for a citation permalink
curl -sS "https://demo.shiowavelab.com/api/v1/facts?id=sec-8k-0001193125-26-442707" | jq '{missing_ids, items}'

# 7. List live entities with per-entity counts, or search by name, ticker, or key person
curl -sS "https://demo.shiowavelab.com/api/v1/entities?status=live&has_facts=true" | jq '.items[] | {slug, facts_count, clean_actions_count, latest_event_date}'
curl -sS "https://demo.shiowavelab.com/api/v1/entities?search=saylor" | jq '.items[].slug'

# 8. Inspect pure-crypto assets and check has_price_series before requesting prices
curl -sS "https://demo.shiowavelab.com/api/v1/assets?category=token" | jq '.items[] | {symbol, facts_count, has_price_series, latest_price}'

# 9. Fetch 1Y daily USD closes for BTC (or MSTR, COIN, ETH, GLXY, TSLA, NVDA)
curl -sS "https://demo.shiowavelab.com/api/v1/prices?symbol=BTC&range=1Y" | jq '{symbol, source, latest_price, change_pct, points: (.series | length)}'

# 10. Audit E1-E6 denoising counts and the N=50 manual audit scorecard (check audit_covers_current_snapshot)
curl -sS "https://demo.shiowavelab.com/api/v1/quality" | jq .
```

### Manual Audit Scope

The N=50 manual audit (`manual_audit`) was sampled on the `2026-12-21T14:25:12Z` snapshot. When `manual_audit.audit_covers_current_snapshot` is `false`, report its false-positive rate only as a historical reference for that earlier snapshot; do not present it as a measurement of the current facts.

### UI Deep-Link Templates

- Voice Detail page: `https://demo.shiowavelab.com/?voice=<entity_slug>` (or `/?entity=<entity_slug>` or `/#voice/<entity_slug>`), e.g. `/?voice=strategy`, `/?voice=coinbase`, `/?voice=arthur-hayes`
- Asset Detail page: `https://demo.shiowavelab.com/?asset=<SYMBOL>` (or `/#asset/<SYMBOL>`), e.g. `/?asset=BTC`, `/?asset=MSTR`, `/?asset=USDC`
- Live Stream search: `https://demo.shiowavelab.com/?q=<query>`

---

## Two-Call Agent Lookup Playbook

To answer *"What did `<entity>` say, what did they do on SEC or on-chain, and why was a record denoised to `Unknown`?"* unambiguously in 1–2 calls:

1. **Call 1**: `GET /api/v1/facts?entity=<entity_slug>&has_statement=true&compact=true` (or `?asset=<SYMBOL>&has_statement=true`, or `?entity=<entity_slug>&has_exclusions=true&limit=50` to inspect denoised filings/transfers, following `next_offset` for more pages).
   - **What they said**: Read `item.statement` (`published_at`, `speaker`, `quote_verbatim`, `source_url`). If `null`, state explicitly that no verified primary statement is attached.
   - **What they did**: Read `item.sec_filing` (`form_type`, `accession_number`, `event_date`, `filing_date`, `reporting_owner`, `officer_title`, `security_title`, `transaction_code`, `shares`, `price`, `aff_10b5_one`, `edgar_url`; the four Form 4 provenance fields are absent on Form 8-K) and/or `item.onchain` (`chain`, `tx_hash`, `explorer_url`, `summary`, `confidence`). Note that `tx_hash: null` indicates a verified `L2` wallet reference only, not a concrete executed transaction.
   - **Why denoised to `Unknown`**: Read `item.exclusions[]` (`rule_id`, `raw_code`, and `evidence_note` unless `compact=true`), `item.verdict_reasons[]` (e.g. `EXCLUSION:E1_10B5_1`, `NO_STATEMENT`, `L3_WALLET`), and `item.verdict`.
2. **Call 2 (optional context)**: `GET /api/v1/entities?search=<name>` (for entity CIK, Ondo BSC link, L2 wallet references, and per-entity counts) or `GET /api/v1/prices?symbol=<SYM>&range=1Y` (only when `has_price_series === true` in `/api/v1/assets`).

---

## Anti-Hallucination & Provenance Rules for Agents

1. **Never fabricate quotes, URLs, transaction hashes, CIKs, accession numbers, reporting owners, officer titles, or contract addresses**: Every claim must trace directly to fields returned by the API (`statement.source_url`, `sec_filing.edgar_url`, `sec_filing.accession_number`, `onchain.explorer_url`). When a field is `null` or absent (e.g. `officer_title: null`, or Form 8-K records without `accession_number`), report it as unavailable or unverified.
2. **Preserve verbatim quotes exactly**: Do not paraphrase or alter `statement.quote_verbatim` when citing primary remarks.
3. **Never synthesize or copy price series**: When `/api/v1/assets` reports `has_price_series: false` (e.g., USD stablecoins `USDC`/`USDT`/`USDS`, delisted `SMLR`, JPY-only `3350.T`, or wrapped LSTs `WSTETH`/`WEETH`), do not call `/api/v1/prices` for that symbol and do not substitute another asset's series.
4. **Wallet Attribution Confidence Tiers**:
   - `L1`: Cryptographically signed proof or explicit self-disclosure from the subject.
   - `L2`: Corroborated multi-source public attribution (e.g., Etherscan public labels). Wallet-only records (`tx_hash: null`) never emit `Aligned` or `Apparent Divergence`.
   - `L3`: Single-source tag or heuristic cluster; triggers the tri-state hard gate below.

---

## Six Deterministic Exclusion Rules (`E1` - `E6`)

| Rule ID | Trigger Condition | Rationale |
| --- | --- | --- |
| `E1_10B5_1` | Form 4 `<aff10b5One>` checkbox checked, footnote matches `Rule 10b5-1`, or Form 10-Q Item 5 plan disclosure | Pre-scheduled trading plans do not reflect discretionary timing |
| `E2_TAX_OPTION_GIFT` | Form 4 transaction codes `F`, `M`, `A`, `X`, `G`, `C`, or `W` | Tax withholding, option exercises, equity awards, and gifts are non-open-market |
| `E3_DEFI_LOCKUP` | Staking, vault lockup, or collateralized DeFi borrow/repay | Balance movement into protocol contracts is not a directional spot sale |
| `E4_CEX_HOTWALLET` | Exchange hot/cold wallet reshuffle without counterparty execution proof | Custodial transfers do not establish open-market disposition |
| `E5_OTC_MM_NEUTRAL` | Market-maker, OTC liquidity desk, or delta-neutral hedge flow (including Abraxas Capital, `Galaxy Digital: OTC` wallet, and Category D3 entities) | Inventory management and neutral arbitrage are non-directional |
| `E6_UNVERIFIED_RUMOR` | Secondary unattributed claim lacking verifiable primary source or verbatim quote | Prevents rumor propagation in structured comparisons |

---

## Tri-State Hard Gate

Every fact resolves deterministically to one of three neutral states:

- `Aligned`: Verified verbatim statement and post-window, non-excluded directional filing or concrete `L1`/`L2` on-chain action share the same direction.
- `Apparent Divergence`: Verified verbatim statement and post-window, non-excluded directional filing or concrete `L1`/`L2` on-chain action move in opposite directions.
- `Unknown`: Forced whenever **any** of the following holds:
  1. Any exclusion rule `E1` - `E6` triggers.
  2. Mandatory disclosure window has not elapsed (`T+2` business days for Form 4; `T+4` business days for Form 8-K).
  3. Wallet attribution confidence is `L3`.
  4. No verified verbatim executive statement is attached (`statement` is `null`).
  5. No paired SEC filing or concrete on-chain transaction (`tx_hash` is `null`).

`Apparent Divergence` is strictly forbidden under any hard-gate condition. When reporting results, agents must use neutral, factual, English-only wording describing observable filings, quotes, and exclusions.
