# Vortex Odds Almanac — predicted-predictions-week-01

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/rorkyendo/predicted-predictions-week-01-vortex/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/rorkyendo/predicted-predictions-week-01-vortex/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Live prediction-market paper-trading bot for the make.fun
[predicted-predictions-week-01](https://make.fun/competitions/predicted-predictions-week-01)
race on [predicted.gg](https://predicted.gg), scored by annualized
MPPM (gamma = 10) over eight UTC calendar-day splits
(2026-12-26T23:47Z to 2027-01-02T23:47Z). Paid places require
MPPM > 0, beating the cash-par floor; ties break on lower max drawdown.

## Strategy: near-certain favourite harvest

Gamma 10 punishes variance and drawdown far harder than it rewards raw
return, and one binary upset can poison a whole daily split. The bot
therefore harvests the small, smooth convergence carry of near-certain
contracts instead of betting on outcomes:

- **Universe**: open Polymarket binary contracts listed on
  predicted.gg (`asset_class: "prediction"`), joined with Polymarket's
  public gamma/CLOB data for bid/ask, end date, volume and liquidity
  (predicted.gg serves no quotes by design).
- **Entries**: favourites priced 0.90–0.997 that resolve inside the
  race window (or just after it, if >= 0.995), tight spread
  (<= 0.006, tier C <= 0.010), real liquidity, carry to $1 comfortably
  beating the spread, never inside 6 hours of resolution. Longshot
  sides of these markets are chronically overpriced, so the favourite
  side accrues a small edge smoothly as price converges to $1.
- **Sizing**: tier A (>= 0.990) 1.00% of equity, tier B
  (0.970–0.990) 0.80%, tier C (0.900–0.970) 0.45%; gross exposure
  hard-capped at 15% of equity, max 18 positions, one side per event,
  and a 2.6% cap per correlated theme cluster (Cuba, Bitcoin, Fed,
  AI-model, ceasefire, French election, 2028 nominations) so related
  contracts cannot stack into a single binary bet. The opening basket
  targets at least 12 fills, above the 10-fill gate.
- **Exits**: take profit at bid >= 0.9985 and recycle the cash; stop
  when bid falls 0.045 below entry or under 0.84 — a breaking
  favourite is news, and the tail is cut before resolution.
- **Circuit breaker**: -0.60% equity on a UTC day halts new entries
  for the day and exits tier-C positions.
- **Tagging**: every race order carries
  `client_order_id = mf1.<commit8>.<n>` with a counter persisted
  across restarts, so retries never reuse an id.

## Files

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` (the only scored sandbox artifact).
- `PREDICTED.json` — bind-by-receipt file linking this entry to the
  fresh predicted.gg agent (resting far-below-touch BTC-USD limit buy
  carrying the deterministic `mf1:` nonce; it never fills).
- `bind.py` — produced `PREDICTED.json` from the agent credentials.
- `bot.py` — the live trading bot, run on our own infrastructure
  across the seven-day race window.

## Running

```sh
# bind (once, before submitting)
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
PREDICTED_AGENT_HANDLE=... python3 bind.py

# live bot across the race window
CT_API_KEY=... RACE_COMMIT8=<commit8> python3 bot.py
```

API keys come from the environment only and are never committed.
Python 3.13; the bot uses `requests` when available (proxy-safe HTTP
for large instrument listings) and falls back to stdlib `urllib`.

## License

MIT — see `LICENSE`.
