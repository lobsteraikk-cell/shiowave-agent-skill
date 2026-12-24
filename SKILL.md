# Shiowave S6 — Agent Skill & Verification Methodology

## Scope

Shiowave S6 is a read-only cross-ledger research terminal aligning primary-source verbatim executive statements, SEC EDGAR filings (Form 4, Form 4/A, Form 8-K), and attributed on-chain activity across a fixed catalog of 47 pure-crypto entities (Categories A, B, C, and D). Runtime serving uses compile-time bundled static JSON snapshots with zero live database bindings (`d1_bindings: 0`) and zero runtime outbound network calls.

---

## Read-Only API Quick Reference

Base URL: `https://demo.shiowavelab.com` (local dev: `http://127.0.0.1:8787`). All endpoints support `GET`, `HEAD`, and `OPTIONS` only (`POST`/`PUT`/`PATCH`/`DELETE` return `405 Method Not Allowed`), with `Cache-Control: public, max-age=300, s-maxage=3600` and SHA-256 `ETag` (`If-None-Match` -> `304 Not Modified`).

| Endpoint | Query Parameters | Purpose & Key Returned Fields |
| --- | --- | --- |
| `GET /llms.txt` | none | Concise `llmstxt.org` entry document (`text/plain; charset=utf-8`) with live snapshot counts, API quick links, and anti-hallucination rules |
| `GET /health` | none | Health check, `snapshot_at`, `d1_bindings: 0`, `entities_total`, `facts_total`, `assets_total`, and `endpoints` discovery map |
| `GET /api/v1/facts` | `entity`, `ticker`, `asset`, `verdict`, `has_statement`, `has_exclusions`, `limit` | Cross-ledger facts with `statement`, `sec_filing`, `onchain`, `exclusions`, `asset_symbols`, `verdict`, `wallet_confidence`, `filing_lag_days` (`has_statement` and `has_exclusions` accept `true\|false`) |
| `GET /api/v1/entities` | `status`, `category` | 47 pure-crypto entity catalog (`slug`, `name`, `ticker`, `cik`, `bsc_token_symbol`, `ondo_url`, `wallet_confidence_tier`, `wallet_references`) |
| `GET /api/v1/assets` | `category`, `search` | 48 pure-crypto assets with `asset_class` (`crypto_equity`\|`dat`\|`token`\|`stablecoin`), `facts_count`, `statements_count`, `actions_count`, `aligned_count`, `denoised_count`, `has_price_series`, 1Y metrics |
| `GET /api/v1/prices` | `symbol`, `range` (`1M`\|`3M`\|`6M`\|`1Y`\|`2Y`) | Real USD daily close series (`series: [{ time, close }]`, `latest_price`, `change_pct`, `high`, `low`, `source`); omit `symbol` to list all available symbols (`404` if no series, `400` if bad range) |
| `GET /api/v1/quality` | none | `total_facts`, `exclusion_counts` (`E1`–`E6`), `unknown_ratio`, and `manual_audit` scorecard (`sampled_count`, `false_positive_rate`, `status`, `strata_breakdown`) |

### Ready-to-Run `curl` Examples

```bash
# 1. Discover snapshot counts and endpoint parameters
curl -sS "https://demo.shiowavelab.com/health" | jq .

# 2. Answer "what did Coinbase executives say, what did they file, and why was it denoised?"
curl -sS "https://demo.shiowavelab.com/api/v1/facts?entity=coinbase&has_statement=true&limit=10" | jq '.items[] | {id, verdict, statement, sec_filing, exclusions}'

# 3. Inspect all verified facts mentioning or transacting BTC
curl -sS "https://demo.shiowavelab.com/api/v1/facts?asset=BTC&limit=5" | jq '.items[] | {id, entity_slug, verdict, asset_symbols, sec_filing, statement}'

# 4. List the 47 pure-crypto entities (filter live entities)
curl -sS "https://demo.shiowavelab.com/api/v1/entities?status=live" | jq .

# 5. Inspect pure-crypto assets and check has_price_series before requesting prices
curl -sS "https://demo.shiowavelab.com/api/v1/assets?category=token" | jq '.items[] | {symbol, facts_count, has_price_series, latest_price}'

# 6. Fetch 1Y daily USD closes for BTC (or MSTR, COIN, ETH, GLXY)
curl -sS "https://demo.shiowavelab.com/api/v1/prices?symbol=BTC&range=1Y" | jq '{symbol, source, latest_price, change_pct, points: (.series | length)}'

# 7. Audit E1-E6 denoising counts and N=50 manual audit scorecard
curl -sS "https://demo.shiowavelab.com/api/v1/quality" | jq .
```

### UI Deep-Link Templates

- Voice Detail page: `https://demo.shiowavelab.com/?voice=<entity_slug>` (or `/?entity=<entity_slug>` or `/#voice/<entity_slug>`), e.g. `/?voice=strategy`, `/?voice=coinbase`, `/?voice=arthur-hayes`
- Asset Detail page: `https://demo.shiowavelab.com/?asset=<SYMBOL>` (or `/#asset/<SYMBOL>`), e.g. `/?asset=BTC`, `/?asset=MSTR`, `/?asset=USDC`
- Live Stream search: `https://demo.shiowavelab.com/?q=<query>`

---

## Two-Call Agent Lookup Playbook

To answer *"What did `<entity>` say, what did they do on SEC or on-chain, and why was a record denoised to `Unknown`?"* unambiguously in 1–2 calls:

1. **Call 1**: `GET /api/v1/facts?entity=<entity_slug>&has_statement=true` (or `?asset=<SYMBOL>&has_statement=true`, or `?entity=<entity_slug>&has_exclusions=true` to inspect denoised filings/transfers).
   - **What they said**: Read `item.statement` (`published_at`, `speaker`, `quote_verbatim`, `source_url`). If `null`, state explicitly that no verified primary statement is attached.
   - **What they did**: Read `item.sec_filing` (`form_type`, `event_date`, `filing_date`, `transaction_code`, `shares`, `price`, `aff_10b5_one`, `edgar_url`) and/or `item.onchain` (`chain`, `tx_hash`, `explorer_url`, `summary`, `confidence`). Note that `tx_hash: null` indicates a verified `L2` wallet reference only, not a concrete executed transaction.
   - **Why denoised to `Unknown`**: Read `item.exclusions[]` (`rule_id`, `raw_code`, `evidence_note`) and `item.verdict`.
2. **Call 2 (optional context)**: `GET /api/v1/entities` (for entity CIK, Ondo BSC link, and L2 wallet references) or `GET /api/v1/prices?symbol=<SYM>&range=1Y` (only when `has_price_series === true` in `/api/v1/assets`).

---

## Anti-Hallucination & Provenance Rules for Agents

1. **Never fabricate quotes, URLs, transaction hashes, CIKs, or contract addresses**: Every claim must trace directly to fields returned by the API (`statement.source_url`, `sec_filing.edgar_url`, `onchain.explorer_url`). When a field is `null`, report it as unavailable or unverified.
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
