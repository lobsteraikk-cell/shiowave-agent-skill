# Shiowave Agent Skill

Read-only cross-ledger clean fact skill and deterministic SQL anti-false-positive pre-check validator for **Shiowave** (`https://shiowavelab.com`).

Shiowave aligns primary-source verbatim public statements, SEC EDGAR filings (`Form 4`, `Form 4/A`, `Form 8-K`), and attributed on-chain activity across crypto traders, whales, KOLs, and crypto-related US public companies (including digital-asset treasuries and BSC tokenized US equities).

## What Is in This Repository

| File | Description |
| --- | --- |
| [`SKILL.md`](./SKILL.md) | Agent-ready skill specification: read-only REST endpoints (`/api/v1/*`, `/llms.txt`), two-call lookup playbook, `L1`–`L3` wallet attribution tiers, `E1`–`E6` deterministic exclusion rules, and the tri-state hard gate (`Aligned` / `Apparent Divergence` / `Unknown`). |
| [`precheck_sql.py`](./precheck_sql.py) | Standalone, zero-dependency Python 3 deterministic pre-check validator demonstrating Shiowave's six local ingestion gates before any write reaches production storage. |
| [`LICENSE`](./LICENSE) | MIT License. |

## Core Design Principles

1. **Deterministic Noise Exclusion (`E1`–`E6`)**: Explicitly strips `Rule 10b5-1(c)` pre-scheduled plans (`E1`), tax withholding / option exercises / gifts (`E2`), DeFi collateral & lockups (`E3`), CEX hot-wallet sweeps (`E4`), OTC / market-maker / delta-neutral flows (`E5`), and unverified rumors (`E6`).
2. **Conservative `Unknown` Hard Gate**: When any exclusion triggers, a statutory SEC filing window (`T+2` business days for Form 4; `T+4` for Form 8-K) has not elapsed, wallet attribution is `L3` (uncorroborated third-party tag), or a verified verbatim statement is absent, the output deterministically resolves to `Unknown` rather than guessing.
3. **Read-Only Archive Boundary**: Shiowave is strictly an objective, read-only public data archive with primary source links and timestamps. It does not provide investment recommendations, subjective credit scores, ratings, or trade execution.

## Quickstart

### 1. Run the Deterministic Pre-Check Validator Locally

```bash
python3 precheck_sql.py --self-test
```

Validate any SQL batch file against the six local safety and anti-false-positive gates:

```bash
python3 precheck_sql.py path/to/batch.sql
```

### 2. Query the Read-Only Agent Endpoints

See [`SKILL.md`](./SKILL.md) for the full parameter schema and anti-hallucination rules. Example calls (when the public proof terminal is live at `https://demo.shiowavelab.com`):

```bash
# Discover snapshot counts and endpoint parameters
curl -sS "https://demo.shiowavelab.com/health" | jq .

# Inspect cross-ledger facts with primary statements and exclusion logs
curl -sS "https://demo.shiowavelab.com/api/v1/facts?entity=coinbase&has_statement=true&limit=10" | jq .

# Inspect deterministic E1-E6 denoising counts and manual audit scorecard
curl -sS "https://demo.shiowavelab.com/api/v1/quality" | jq .
```

## Links

- Public site: https://shiowavelab.com
- Proof terminal & agent endpoints: https://demo.shiowavelab.com (and `/llms.txt`, `/skill`)
- X: https://x.com/ShiowaveLab
