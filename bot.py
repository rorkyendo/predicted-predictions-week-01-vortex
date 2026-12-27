#!/usr/bin/env python3
"""Vortex Odds Almanac — live prediction-market bot for predicted-predictions-week-01.

Strategy (written for this race, gamma=10 MPPM over 8 UTC day splits):
near-certain favourite harvest. Binary contracts priced 0.90-0.997 that
resolve inside (or just after) the race window converge to $1 as the
deadline nears; the longshot side of these markets is chronically
overpriced, so the favourite side carries a small positive edge that
accrues smoothly day by day — exactly the return shape gamma=10
rewards. Variance is the enemy, so sizing is tiny and diversified:

- Tier A (ask >= 0.990): 1.00% of equity per market
- Tier B (0.970-0.990):  0.80% of equity per market
- Tier C (0.900-0.970):  0.45% of equity per market
- Gross exposure hard cap 15% of equity, max 18 positions, one side
  per event, theme-cluster cap 2.6% (Cuba / Bitcoin / Fed / AI-model /
  ceasefire / French-election / 2028-nomination clusters are correlated
  and must not stack into one binary bet).
- Entry only with a tight book (spread <= 0.006, tier C <= 0.010),
  real liquidity, and resolution close enough that convergence, not
  mark noise, drives the return. No entry inside 6h of resolution.
- Exits: take profit at bid >= 0.9985 (recycle the cash), stop when
  bid falls 0.045 below entry or under 0.84 (a favourite breaking down
  is news, not noise — cut the binary tail before resolution).
- Daily circuit breaker: -0.60% equity on a UTC day halts new entries
  for the day and exits tier-C positions.
- Fill floor: the opening basket targets >= 12 fills, above the
  10-fill gate, without forcing bad trades later in the week.

Prices: predicted.gg serves no quotes; Polymarket's public gamma +
CLOB book APIs provide bid/ask/end-date/volume for the same contracts
(symbol mapping mirrors the venue's slug convention). Orders execute
on predicted.gg as market orders, asset_class="prediction",
time_in_force="gtc", every one tagged client_order_id mf1.<commit8>.<n>
with a persisted counter.

Env: CT_API_KEY, RACE_COMMIT8; optional PREDICTED_API_URL, BOT_STATE,
POLL_INTERVAL_SEC. Python 3.13; uses requests when available (proxy-safe
HTTP), stdlib urllib otherwise. Never commit the API key.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["RACE_COMMIT8"].lower()
assert re.fullmatch(r"[0-9a-f]{8}", COMMIT8), "RACE_COMMIT8 must be 8 hex chars"
STATE_PATH = Path(os.environ.get("BOT_STATE", "bot-state.json"))
POLL_SEC = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
UA = "vortex-odds-almanac/1.0"
RACE_END = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc).timestamp()

TOTAL_CAP = 0.15
MAX_POSITIONS = 18
CLUSTER_CAP = 0.026
TIERS = [(0.990, 0.997, 0.0100), (0.970, 0.990, 0.0080), (0.900, 0.970, 0.0045)]
TAKE_PROFIT_BID = 0.9985
STOP_DROP = 0.045
HARD_EXIT_BID = 0.84
DAILY_BREAKER = 0.006
SCAN_EVERY_SEC = 1200

CLUSTERS = [
    ("cuba", ("CUBA", "CUBAN", "MIGUEL", "DIAZ", "DAZ_CANEL")),
    ("bitcoin", ("BITCOIN", "SATOSHI")),
    ("fed", ("FED_", "_FED", "INTEREST_RATES")),
    ("ai-model", ("GOOGLE_HAVE", "OPENAI_HAVE", "AI_CHIP", "CLARITY_ACT", "VARIATIONAL")),
    ("ceasefire", ("CEASEFIRE", "HORMUZ", "IRAN")),
    ("french", ("FRENCH",)),
    ("nomination-2028", ("2028",)),
    ("epl", ("ENGLISH", "PREMIER")),
]


def cluster_of(symbol: str) -> str:
    for name, keys in CLUSTERS:
        if any(k in symbol for k in keys):
            return name
    return symbol


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


try:
    import requests as _requests
except Exception:  # stdlib fallback below
    _requests = None


def http_json(url: str, payload=None, auth: bool = False, timeout: int = 25):
    # requests is preferred when present: some egress proxies truncate
    # large chunked urllib responses (observed on /v1/instruments).
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": UA}
    if auth:
        headers["Authorization"] = f"Bearer {KEY}"
    last = None
    for attempt in range(3):
        try:
            if _requests is not None:
                resp = _requests.request("POST" if payload is not None else "GET", url,
                                         json=payload, headers=headers, timeout=timeout)
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} {url}: {resp.text[:300]}")
                return resp.json()
            data = None if payload is None else json.dumps(payload).encode()
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except RuntimeError:
            raise
        except Exception as exc:  # transient network / 5xx: retry, then surface
            last = exc
            if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
                body = exc.read().decode(errors="replace")[:300]
                raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def api(path: str, payload=None):
    return http_json(API + path, payload=payload, auth=True)


# --- Polymarket public data (prices only; execution is predicted.gg) ---

def contract_symbol(slug: str, side: str, token: str) -> str:
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


def fetch_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    books: dict[str, tuple[float, float]] = {}
    for i in range(0, len(tokens), 10):
        chunk = tokens[i:i + 10]
        try:
            docs = http_json("https://clob.polymarket.com/books",
                             payload=[{"token_id": t} for t in chunk])
        except Exception as exc:
            log(f"books chunk failed: {exc}")
            continue
        for doc in docs:
            bids = [float(l["price"]) for l in doc.get("bids") or []]
            asks = [float(l["price"]) for l in doc.get("asks") or []]
            if bids and asks:
                books[doc["asset_id"]] = (max(bids), min(asks))
    return books


def scan_universe() -> dict[str, dict]:
    """Open prediction instruments joined with Polymarket book/end/volume."""
    listed: dict[str, dict] = {}
    cursor = ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=200"
        if cursor:
            path += f"&cursor={cursor}"
        page = api(path)
        for inst in page.get("items", []):
            if inst.get("tradable") and not inst.get("close_only"):
                listed[inst["symbol"]] = inst
        if not page.get("has_more"):
            break
        cursor = page.get("next_cursor") or ""
        if not cursor:
            break
    found: dict[str, dict] = {}
    for offset in range(0, 500, 100):
        markets = http_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}")
        for m in markets:
            tokens = m.get("positionIds" if m.get("version") == "v2" else "clobTokenIds") or []
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if not m.get("slug") or len(tokens) != 2:
                continue
            for side, token in zip(("YES", "NO"), tokens):
                sym = contract_symbol(m["slug"], side, token)
                if sym in listed:
                    end = 0.0
                    if m.get("endDate"):
                        try:
                            end = datetime.fromisoformat(
                                m["endDate"].replace("Z", "+00:00")).timestamp()
                        except ValueError:
                            end = 0.0
                    found[sym] = {
                        "symbol": sym, "token": token, "ends_at": end,
                        "vol24": float(m.get("volume24hr") or 0.0),
                        "liq": float(m.get("liquidityNum") or m.get("liquidity") or 0.0),
                        "event_id": listed[sym].get("event_id") or sym,
                        "name": listed[sym].get("name") or sym,
                    }
        if len(found) >= len(listed) or len(markets) < 100:
            break
    books = fetch_books([v["token"] for v in found.values()])
    for sym, info in found.items():
        book = books.get(info["token"])
        info["bid"], info["ask"] = book if book else (None, None)
    return found


# --- state ---

def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            pass
    return {"seq": int(time.time()), "entries": {}, "day": "", "day_start_equity": 0.0,
            "halted_day": "", "cooldown": {}, "orders": 0}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_PATH)


def tier_for(ask: float):
    for lo, hi, frac in TIERS:
        if lo <= ask <= hi:
            return frac
    return None


def place_order(state: dict, side: str, symbol: str, **kw) -> dict:
    state["seq"] += 1
    cid = f"mf1.{COMMIT8}.{state['seq']}"
    body = {"client_order_id": cid, "symbol": symbol, "asset_class": "prediction",
            "side": side, "type": "market", "time_in_force": "gtc", **kw}
    accepted = api("/v1/orders", payload=body)
    state["orders"] += 1
    order = accepted.get("order") or {}
    log(f"ORDER {side} {symbol} {kw} tag={cid} status={order.get('status')} "
        f"id={order.get('id')} filled_qty={order.get('filled_qty')} fees={order.get('fees')}")
    return accepted


def run_cycle(state: dict, universe: dict[str, dict]) -> None:
    now = time.time()
    account = api("/v1/account")
    equity = float(account.get("equity") or 0.0)
    if equity <= 0:
        raise RuntimeError("equity unavailable")
    positions: dict[str, dict] = {}
    for item in api("/v1/positions").get("items", []):
        qty = float(item.get("qty") or 0.0)
        if qty > 0:
            positions[str(item["symbol"])] = {"qty": qty, "qty_text": str(item.get("qty"))}

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state["day"] != day:
        state["day"] = day
        state["day_start_equity"] = equity
    day_ret = equity / state["day_start_equity"] - 1.0 if state["day_start_equity"] else 0.0
    breaker = day_ret <= -DAILY_BREAKER
    if breaker and state["halted_day"] != day:
        state["halted_day"] = day
        log(f"CIRCUIT BREAKER day_ret={day_ret:.4%} — entries halted, tier-C exits")

    # Refresh books for held + candidate symbols.
    books = fetch_books([universe[s]["token"] for s in universe
                         if s in positions or tier_for(universe[s]["ask"] or 0)])
    for sym, info in universe.items():
        book = books.get(info["token"])
        if book:
            info["bid"], info["ask"] = book

    exposure = 0.0
    cluster_exp: dict[str, float] = {}
    for sym, pos in positions.items():
        info = universe.get(sym) or {}
        mark = info.get("bid") or state["entries"].get(sym, {}).get("px") or 0.0
        val = pos["qty"] * mark
        exposure += val
        cluster_exp[cluster_of(sym)] = cluster_exp.get(cluster_of(sym), 0.0) + val

    # --- exits first ---
    for sym, pos in list(positions.items()):
        info = universe.get(sym)
        if not info or info.get("bid") is None:
            continue
        bid = info["bid"]
        entry = state["entries"].get(sym, {})
        entry_px = entry.get("px") or bid
        reason = None
        if bid >= TAKE_PROFIT_BID:
            reason = "take-profit"
        elif bid <= entry_px - STOP_DROP or bid < HARD_EXIT_BID:
            reason = "stop"
        elif breaker and entry_px < 0.970:
            reason = "breaker-tierC"
        if reason:
            try:
                place_order(state, "sell", sym, qty=pos["qty_text"])
                log(f"EXIT {sym} bid={bid:.3f} entry={entry_px:.3f} reason={reason}")
                state["entries"].pop(sym, None)
                state["cooldown"][sym] = now + 86400
                exposure -= pos["qty"] * bid
                cluster_exp[cluster_of(sym)] = max(
                    0.0, cluster_exp.get(cluster_of(sym), 0.0) - pos["qty"] * bid)
                del positions[sym]
            except Exception as exc:
                log(f"exit refused {sym}: {exc}")
                state["cooldown"][sym] = now + 1800

    # --- entries ---
    held_events = {universe[s]["event_id"] for s in positions if s in universe}
    if not breaker and now < RACE_END - 3600:
        cands = []
        for sym, info in universe.items():
            if sym in positions or info["event_id"] in held_events:
                continue
            if state["cooldown"].get(sym, 0) > now:
                continue
            bid, ask = info.get("bid"), info.get("ask")
            if bid is None or ask is None:
                continue
            frac = tier_for(ask)
            if frac is None:
                continue
            spread = ask - bid
            if spread > (0.010 if ask < 0.970 else 0.006):
                continue
            ends = info["ends_at"]
            if ends and ends < now + 6 * 3600:
                continue  # resolution imminent / proposed: no new binary bet
            # Convergence must happen inside the race: resolves by race
            # end + 36h, or is so near-certain (>=0.995, ends <= +8d)
            # that mark drift still pays.
            if ends > RACE_END + 36 * 3600 and not (ask >= 0.995 and ends <= RACE_END + 8 * 86400):
                continue
            if info["liq"] < 20000 or info["vol24"] < 5000:
                continue
            days = max(0.5, (min(ends, RACE_END) - now) / 86400) if ends else 7.0
            carry_day = ((1.0 - ask) / ask) / days
            # Edge after spread must stay positive: carry to $1 must beat
            # paying the spread twice (in at ask, out at bid).
            if (1.0 - ask) < 1.5 * spread and ask < 0.990:
                continue
            score = carry_day * math.log10(info["liq"] + 10)
            cands.append((score, sym, info, frac, carry_day))
        cands.sort(key=lambda c: -c[0])
        for score, sym, info, frac, carry_day in cands:
            if len(positions) >= MAX_POSITIONS:
                break
            notional = equity * frac
            if exposure + notional > equity * TOTAL_CAP:
                continue
            cl = cluster_of(sym)
            if cluster_exp.get(cl, 0.0) + notional > equity * CLUSTER_CAP:
                continue
            if info["event_id"] in held_events:
                continue
            try:
                accepted = place_order(state, "buy", sym, notional=f"{notional:.2f}")
            except Exception as exc:
                log(f"entry refused {sym}: {exc}")
                state["cooldown"][sym] = now + 1800
                continue
            order = accepted.get("order") or {}
            filled = float(order.get("filled_qty") or 0.0)
            state["entries"][sym] = {"px": info["ask"], "ts": now, "frac": frac,
                                     "name": info["name"]}
            positions[sym] = {"qty": filled or notional / info["ask"],
                              "qty_text": str(filled)}
            held_events.add(info["event_id"])
            exposure += notional
            cluster_exp[cl] = cluster_exp.get(cl, 0.0) + notional
            log(f"ENTRY {sym} ask={info['ask']:.3f} notional=${notional:.0f} "
                f"carry/day={carry_day:.4%} ends={datetime.fromtimestamp(info['ends_at'], timezone.utc).date() if info['ends_at'] else '?'} "
                f"cluster={cl} :: {info['name']}")

    log(f"TICK equity=${equity:,.2f} day_ret={day_ret:+.4%} positions={len(positions)} "
        f"exposure=${exposure:,.0f} ({exposure / equity:.2%}) orders={state['orders']} "
        f"breaker={breaker}")
    save_state(state)


def main() -> int:
    state = load_state()
    log(f"Vortex Odds Almanac starting commit8={COMMIT8} poll={POLL_SEC}s "
        f"cap={TOTAL_CAP:.0%} tiers={TIERS}")
    universe: dict[str, dict] = {}
    last_scan = 0.0
    while True:
        try:
            if time.time() - last_scan > SCAN_EVERY_SEC or not universe:
                universe = scan_universe()
                last_scan = time.time()
                priced = sum(1 for v in universe.values() if v.get("ask"))
                log(f"SCAN instruments={len(universe)} priced={priced}")
            run_cycle(state, universe)
        except Exception as exc:
            log(f"cycle error: {exc}")
        if os.environ.get("ONCE") == "1":
            break
        time.sleep(POLL_SEC)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
