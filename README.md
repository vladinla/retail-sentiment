# Retail sentiment contrarian experiment (paper only)

Runs the same experiment as before, but on GitHub instead of the Grok bot box.
No real trades. All times GMT+3 (Europe/Moscow). Times are fixed UTC offsets, Moscow has no DST.

## How it runs

- GitHub Actions schedule, Monday to Friday (`.github/workflows/scan.yml`):

| UTC cron | GMT+3 | What runs |
|---|---|---|
| 0 7 | 10:00 | morning capture |
| 25 7 | 10:25 | morning catch-up (no-op if 10:00 succeeded) |
| 0 10 | 13:00 | midday check |
| 25 10 | 13:25 | midday catch-up (recovers the morning first if missing) |
| 0 17 | 20:00 | evening check |
| 25 17 | 20:25 | evening catch-up |

- Each run updates `data/` and both dashboards, then commits the result back to the repo.
- Live dashboard: GitHub Pages serves `docs/index.html` (Settings -> Pages -> Deploy from a branch -> main / docs).
- GitHub cron can be 5 to 15 minutes late; `run.py` records lateness per instrument.
- Manual runs: Actions -> retail-sentiment -> Run workflow (mode, date, force).

## Sentiment sources (order)

1. Myfxbook Community Outlook. Myfxbook sits behind Cloudflare and returns 403 to plain HTTP, so the
   runner uses the official Myfxbook API. Add repository secrets `MYFXBOOK_EMAIL` and
   `MYFXBOOK_PASSWORD` (free Myfxbook account). If the secrets are missing or the API fails, the
   reading falls back.
2. OANDA client sentiment. Works directly from GitHub runners. When Myfxbook is unavailable, OANDA
   becomes the deciding source and is marked `backup_used`.
3. IG client sentiment (counts accounts).
4. BTC only: OKX, then Bitget long/short account ratio.

OANDA and IG are always recorded. Same threshold and scoring as the original experiment:
70% or more on one side -> trade against the crowd at the 10:00 price; WIN / LOSS when the move
reaches the minimum (20 pips forex, 0.20 USD/JPY, $2 gold, $200 BTC); otherwise NEUTRAL
(reported in chat as "still open").

Prices: Swissquote mid for forex and gold, Coinbase spot for Bitcoin, then the other public feeds
as fallback. Retries every 30 s up to 12 minutes.

## Secrets (Settings -> Secrets and variables -> Actions)

| Secret | Needed for | Optional |
|---|---|---|
| `MYFXBOOK_EMAIL` | Myfxbook API login | yes (falls back to OANDA) |
| `MYFXBOOK_PASSWORD` | Myfxbook API login | yes |
| `TELEGRAM_BOT_TOKEN` | reports at 13:00 / 20:00 and morning failure alerts | yes |
| `TELEGRAM_CHAT_ID` | target chat for those reports | yes |

Without Telegram the reports are printed in the Actions log only.

Reports: midday and evening always send; morning sends only when a reading failed; Friday evening
adds the week tally (wins / losses / still open at 13:00 and 20:00).

## Files

- `run.py`: collector, logic, export, reports
- `data/experiment.json`: master log (every day, instrument, all sources, prices, results, failures)
- `data/readings.csv`: one row per day and instrument
- `data/dashboard.json`, `dashboard.html`, `docs/index.html`: dashboard data and page
- `data/attempts.jsonl`: every source attempt
- `raw/`: saved Myfxbook page text for each morning capture

## Manual local run

```
pip install -r requirements.txt
python run.py test-sources      # live check, logs nothing
python run.py export            # rebuild dashboard only
```
