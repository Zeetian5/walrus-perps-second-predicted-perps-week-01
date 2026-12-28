#!/usr/bin/env python3
"""Walrus Perps Second — fresh predicted.gg perpetuals desk (revised).

Built for make.fun bounty predicted-perps-week-01 (fee $0, $100/25,
deadline 2027-01-02T23:48Z, Force_Last).  This is a replacement desk:
the previous entry concentrated to ~4.2x gross and died on day brakes,
so every limit here is written to make that shape impossible.

Strategy
--------
Hourly Coinbase candles for BTC/ETH/SOL/HYPE feed a multi-horizon
trend score (EMA12 vs EMA48, 24h and 72h momentum, distance from the
7-day mean), each leg scaled by realised hourly volatility and squashed
with tanh into [-1, 1].  Target weights are inverse-volatility, capped
per name (BTC 90%, ETH 80%, SOL 70%, HYPE 50% of equity), with gross
exposure soft-capped near 2.0x equity and hard-capped at 2.5x.  The
desired gross also shrinks when the average signal is weak, so a flat
tape means a small book instead of forced leverage.

Risk guards (all flatten, then halt)
------------------------------------
* Hard stop: equity 2.5% below its recorded peak -> flat, halt 12h.
* Trailing lock: peak at least +3% over the $100k start and equity
  1.5% below that peak -> flat, halt 12h (bank the run early).
* Day guard (UTC): -2.2% on the day -> flat until next UTC day;
  +4.0% on the day -> flat and bank until next UTC day.
* Schedule: no new opens inside T-12h, targets halved inside T-6h,
  fully flat inside T-2h of the deadline.
* Fill insurance: inside T-24h, if fewer than 16 fills are known,
  order slices shrink to $2,500 so the >=10-fill gate is cleared by
  several small tagged orders instead of one big one.

Execution rules
---------------
* Dry-run by default.  ``--live`` refuses to run unless the COMMIT8
  environment variable holds the submitted commit's first 8 hex chars,
  because >=80% of accepted orders must be tagged ``mf1.<commit8>.<n>``.
* The tag sequence is persisted to the state file BEFORE each POST and
  never reused, so a crash can burn a number but never duplicate one.
* One slice per name per cycle, at most 15% of equity (venue refuses
  orders above 25% of equity, and its per-minute volume cap aggregates
  same-side orders, so splitting inside one minute buys nothing).
* Sign flips close the exact held quantity first; the new side opens
  on a later cycle.  Closes always use the exact position quantity.
* Venue transport is curl (urllib truncates some large responses);
  a failed fills read is non-fatal and only disables fill insurance.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

VENUE = "https://predicted.gg"
COINBASE = "https://api.exchange.coinbase.com"
CRED_FILE = Path.home() / ".predicted" / "agent-perps-week2.json"
STATE_FILE = Path.home() / ".predicted" / "perps-week2-state.json"
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
START_EQUITY = 100_000.0

# symbol -> (coinbase product, per-name cap as equity fraction, qty decimals)
UNIVERSE = {
    "BTC-PERP.HYPERLIQUID": ("BTC-USD", 0.90, 5),
    "ETH-PERP.HYPERLIQUID": ("ETH-USD", 0.80, 4),
    "SOL-PERP.HYPERLIQUID": ("SOL-USD", 0.70, 2),
    "HYPE-PERP.HYPERLIQUID": ("HYPE-USD", 0.50, 2),
}
GROSS_SOFT = 2.0
GROSS_HARD = 2.5
SLICE_FRAC = 0.15          # per order, fraction of equity (venue cap 0.25)
BAND_FRAC = 0.03           # ignore target deltas below 3% of equity
DEADBAND = 0.12            # |score| below this means no position
HARD_STOP = 0.025          # flatten this far below peak equity
TRAIL_ARM = 1.03           # trailing lock arms at peak >= start * this
TRAIL_GIVEBACK = 0.015     # ...and fires this far below that peak
DAY_LOSS = 0.022           # UTC day guard, flatten + halt
DAY_BANK = 0.04            # UTC day profit bank, flatten + halt
INSURANCE_SLICE = 2_500.0  # slice cap while topping up the fill count
INSURANCE_FILLS = 16       # aim safely above the 10-fill gate


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


# ---------------------------------------------------------------- venue
def _curl(method: str, url: str, key: str | None = None,
          body: dict | None = None, timeout: int = 30) -> tuple[int, dict]:
    cmd = ["curl", "-sS", "-m", str(timeout), "-w", "\n%{http_code}",
           "-X", method, url, "-H", "Accept: application/json"]
    if key:
        cmd += ["-H", f"Authorization: Bearer {key}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json",
                "--data-binary", json.dumps(body)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout + 10).stdout
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 0, {"error": str(exc)}
    text, _, code = out.rpartition("\n")
    try:
        payload = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError:
        payload = {"raw": text[:300]}
    return (int(code) if code.strip().isdigit() else 0), payload


class Venue:
    """Thin predicted.gg client; the API key is never printed."""

    def __init__(self, key: str):
        self.key = key

    def account(self) -> dict:
        code, payload = _curl("GET", f"{VENUE}/v1/account", self.key)
        if code != 200:
            raise RuntimeError(f"account read failed {code}: {str(payload)[:200]}")
        return payload

    def positions(self) -> list[dict]:
        code, payload = _curl("GET", f"{VENUE}/v1/positions", self.key)
        if code != 200:
            raise RuntimeError(f"positions read failed {code}")
        return payload.get("items", [])

    def fill_count(self) -> int | None:
        """Best-effort fill count; None when the read fails (non-fatal)."""
        code, payload = _curl("GET", f"{VENUE}/v1/fills?limit=100", self.key)
        if code != 200 or not isinstance(payload, dict):
            log(f"fills read failed ({code}); fill insurance off this cycle")
            return None
        items = payload.get("items", [])
        return len(items) + (100 if payload.get("has_more") else 0)

    def place_order(self, body: dict) -> tuple[int, dict]:
        return _curl("POST", f"{VENUE}/v1/orders", self.key, body)


def load_api_key() -> str:
    return json.loads(CRED_FILE.read_text())["api_key"]


def coinbase_closes(product: str, hours: int = 200) -> list[float]:
    """Hourly closes, oldest first.  Coinbase returns newest first."""
    end = int(time.time())
    start = end - hours * 3600
    url = (f"{COINBASE}/products/{product}/candles?granularity=3600"
           f"&start={start}&end={end}")
    code, payload = _curl("GET", url)
    if code != 200 or not isinstance(payload, list) or len(payload) < 80:
        raise RuntimeError(f"candles for {product} failed ({code})")
    rows = sorted(payload, key=lambda r: r[0])  # [ts, low, high, open, close, vol]
    return [float(r[4]) for r in rows]


# ---------------------------------------------------------------- signal
def ema(values: list[float], span: int) -> float:
    k = 2.0 / (span + 1)
    acc = values[0]
    for v in values[1:]:
        acc = v * k + acc * (1 - k)
    return acc


def hourly_vol(closes: list[float]) -> float:
    rets = [math.log(b / a) for a, b in zip(closes[-73:], closes[-72:])]
    if len(rets) < 10:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0008)


def trend_score(closes: list[float]) -> float:
    """Vol-scaled multi-horizon trend, squashed to [-1, 1]."""
    price = closes[-1]
    vol = hourly_vol(closes)
    legs = [
        (ema(closes, 12) / ema(closes, 48) - 1.0) / (vol * math.sqrt(24)),
        (price / closes[-25] - 1.0) / (vol * math.sqrt(24)),
        (price / closes[-73] - 1.0) / (vol * math.sqrt(72)),
        (price / (sum(closes[-168:]) / len(closes[-168:])) - 1.0)
        / (vol * math.sqrt(48)),
    ]
    raw = 0.35 * legs[0] + 0.30 * legs[1] + 0.20 * legs[2] + 0.15 * legs[3]
    return math.tanh(raw)


def target_weights(scores: dict[str, float],
                   vols: dict[str, float]) -> dict[str, float]:
    """Inverse-vol weights under per-name caps and the gross caps.

    Desired gross scales with signal strength: a weak tape gets a
    small book.  Weights are signed equity fractions.
    """
    live = {s: sc for s, sc in scores.items() if abs(sc) >= DEADBAND}
    if not live:
        return {s: 0.0 for s in scores}
    strength = sum(abs(sc) for sc in scores.values()) / len(scores)
    desired = GROSS_SOFT * math.tanh(2.0 * strength)
    raw = {s: math.copysign(abs(sc) ** 1.2, sc) / vols[s]
           for s, sc in live.items()}
    scale = desired / sum(abs(v) for v in raw.values())
    weights = {s: raw.get(s, 0.0) * scale for s in scores}
    # Water-fill per-name caps: clamp, then redistribute the freed gross
    # to names still under their cap (at most a few passes for 4 names).
    for _ in range(8):
        excess = 0.0
        room = {}
        for s, w in weights.items():
            cap = UNIVERSE[s][1]
            if abs(w) > cap:
                excess += abs(w) - cap
                weights[s] = math.copysign(cap, w)
            elif w != 0.0:
                room[s] = cap - abs(w)
        if excess <= 1e-9 or not room:
            break
        total_room = sum(room.values())
        for s in room:
            add = min(room[s], excess * room[s] / total_room)
            weights[s] += math.copysign(add, weights[s])
    gross = sum(abs(w) for w in weights.values())
    if gross > GROSS_HARD:
        weights = {s: w * GROSS_HARD / gross for s, w in weights.items()}
    return weights


# ---------------------------------------------------------------- planning
def fmt_qty(qty: float, decimals: int) -> str:
    text = f"{abs(qty):.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


def plan_orders(weights: dict[str, float], held: dict[str, float],
                prices: dict[str, float], equity: float,
                slice_cap: float, allow_opens: bool) -> list[dict]:
    """One slice per name toward its target.  Pure; unit-tested.

    ``held`` maps symbol -> signed quantity.  Each plan entry carries
    symbol, side, qty (string) and the dollar delta it represents.
    """
    plans: list[dict] = []
    for symbol, weight in weights.items():
        price = prices[symbol]
        decimals = UNIVERSE[symbol][2]
        held_qty = held.get(symbol, 0.0)
        held_usd = held_qty * price
        target_usd = weight * equity
        if not allow_opens and abs(target_usd) > abs(held_usd):
            target_usd = held_usd if held_usd * target_usd >= 0 else 0.0
        delta = target_usd - held_usd
        closing = target_usd == 0.0 and held_qty != 0.0
        flipping = held_usd * target_usd < 0
        if flipping:
            delta = -held_usd  # close exact first, open next cycle
            closing = True
        if abs(delta) < BAND_FRAC * equity and not closing:
            continue
        if abs(delta) < 25.0:
            continue
        step = max(-slice_cap, min(slice_cap, delta))
        if closing and abs(delta) <= slice_cap:
            qty_text = fmt_qty(held_qty, 8)  # exact held quantity
            step = delta
        else:
            qty = math.floor(abs(step) / price * 10 ** decimals) / 10 ** decimals
            if qty <= 0:
                continue
            qty_text = fmt_qty(qty, decimals)
        plans.append({"symbol": symbol,
                      "side": "buy" if step > 0 else "sell",
                      "qty": qty_text, "usd": round(step, 2),
                      "closing": closing})
    return plans


def flatten_plans(held: dict[str, float],
                  prices: dict[str, float]) -> list[dict]:
    plans = []
    for symbol, qty in held.items():
        if qty == 0 or symbol not in UNIVERSE:
            continue
        plans.append({"symbol": symbol,
                      "side": "sell" if qty > 0 else "buy",
                      "qty": fmt_qty(qty, 8),
                      "usd": round(-qty * prices.get(symbol, 0.0), 2),
                      "closing": True})
    return plans


# ---------------------------------------------------------------- state
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except json.JSONDecodeError:
            log("state file unreadable; starting fresh state")
    return {"seq": 0, "peak_equity": START_EQUITY, "day": None,
            "day_start_equity": START_EQUITY, "halt_until": None}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(STATE_FILE)


def guard_verdict(state: dict, equity: float,
                  now: datetime) -> tuple[str | None, datetime | None]:
    """Return (reason, halt_until) when a guard demands flattening."""
    peak = max(state.get("peak_equity", START_EQUITY), equity)
    day_start = state.get("day_start_equity", START_EQUITY)
    next_day = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    if equity <= peak * (1 - HARD_STOP) and peak > START_EQUITY * 0.99:
        return f"hard stop: equity {equity:,.0f} is 2.5%+ below peak {peak:,.0f}", \
            now + timedelta(hours=12)
    if peak >= START_EQUITY * TRAIL_ARM and \
            equity <= peak * (1 - TRAIL_GIVEBACK):
        return f"trailing lock: peak {peak:,.0f}, equity {equity:,.0f}", \
            now + timedelta(hours=12)
    if day_start > 0 and equity <= day_start * (1 - DAY_LOSS):
        return f"day guard: {equity / day_start - 1:+.2%} on the UTC day", next_day
    if day_start > 0 and equity >= day_start * (1 + DAY_BANK):
        return f"day bank: {equity / day_start - 1:+.2%} on the UTC day", next_day
    return None, None


# ---------------------------------------------------------------- cycle
def run_cycle(live: bool, commit8: str | None) -> int:
    now = datetime.now(timezone.utc)
    venue = Venue(load_api_key())
    account = venue.account()
    equity = float(account["equity"])
    held: dict[str, float] = {}
    mark: dict[str, float] = {}
    for pos in venue.positions():
        held[pos["symbol"]] = float(pos["qty"])
        if pos.get("mark_price"):
            mark[pos["symbol"]] = float(pos["mark_price"])
    fills = venue.fill_count()

    state = load_state()
    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"] = today
        state["day_start_equity"] = equity
    state["peak_equity"] = max(state.get("peak_equity", START_EQUITY), equity)
    save_state(state)

    closes, prices, scores, vols = {}, {}, {}, {}
    for symbol, (product, _cap, _dec) in UNIVERSE.items():
        closes[symbol] = coinbase_closes(product)
        prices[symbol] = mark.get(symbol, closes[symbol][-1])
        scores[symbol] = trend_score(closes[symbol])
        vols[symbol] = hourly_vol(closes[symbol])

    seconds_left = (DEADLINE - now).total_seconds()
    halt_until = state.get("halt_until")
    halted = bool(halt_until) and \
        datetime.fromisoformat(halt_until) > now
    reason, new_halt = guard_verdict(state, equity, now)

    weights = target_weights(scores, vols)
    if seconds_left <= 6 * 3600:
        weights = {s: w * 0.5 for s, w in weights.items()}
    gross = sum(abs(w) for w in weights.values())
    held_gross = sum(abs(q * prices.get(s, 0.0)) for s, q in held.items())
    log(f"equity ${equity:,.2f} peak ${state['peak_equity']:,.0f} "
        f"fills {fills} held_gross ${held_gross:,.0f} "
        f"({held_gross / equity:.2f}x) target_gross {gross:.2f}x "
        f"T-{seconds_left / 3600:.1f}h live={live}")
    for s in UNIVERSE:
        log(f"  {s.split('-')[0]:5s} px {prices[s]:>12,.2f} "
            f"score {scores[s]:+.2f} vol {vols[s] * 100:.2f}%/h "
            f"target {weights[s] * 100:+.1f}% held {held.get(s, 0.0):g}")

    if reason or seconds_left <= 2 * 3600:
        why = reason or "inside T-2h: flatten for the deadline"
        plans = flatten_plans(held, prices)
        log(f"FLATTEN ({why}); {len(plans)} closing order(s)")
        if new_halt:
            state["halt_until"] = new_halt.isoformat()
            save_state(state)
    elif halted:
        log(f"halted until {halt_until}; no orders this cycle")
        return 0
    else:
        slice_cap = SLICE_FRAC * equity
        if seconds_left <= 24 * 3600 and fills is not None \
                and fills < INSURANCE_FILLS:
            slice_cap = min(slice_cap, INSURANCE_SLICE)
            log(f"fill insurance: {fills} fills at T-{seconds_left / 3600:.1f}h, "
                f"slice cap ${slice_cap:,.0f}")
        plans = plan_orders(weights, held, prices, equity, slice_cap,
                            allow_opens=seconds_left > 12 * 3600)
        if seconds_left <= 24 * 3600 and fills is not None \
                and fills < INSURANCE_FILLS and not plans and not held:
            qty = fmt_qty(INSURANCE_SLICE / prices["BTC-PERP.HYPERLIQUID"], 5)
            plans = [{"symbol": "BTC-PERP.HYPERLIQUID", "side": "buy",
                      "qty": qty, "usd": INSURANCE_SLICE, "closing": False}]
            log("fill insurance: opening a small BTC slice to clear the gate")

    if not plans:
        log("no orders planned this cycle")
        return 0
    for plan in plans:
        log(f"  plan {plan['side']:4s} {plan['qty']:>12s} "
            f"{plan['symbol']} (~${abs(plan['usd']):,.0f})"
            f"{' close' if plan['closing'] else ''}")
    if not live:
        log("dry-run: nothing sent (use --live with COMMIT8 after submit)")
        return 0

    sent = 0
    for plan in plans:
        state["seq"] = int(state.get("seq", 0)) + 1
        save_state(state)  # persist the tag number BEFORE sending
        tag = f"mf1.{commit8}.{state['seq']}"
        body = {"client_order_id": tag, "symbol": plan["symbol"],
                "asset_class": "crypto", "side": plan["side"],
                "type": "market", "time_in_force": "gtc",
                "qty": plan["qty"],
                "position_effect": "close" if plan["closing"] else "open"}
        code, payload = venue.place_order(body)
        order = payload.get("order", {}) if isinstance(payload, dict) else {}
        log(f"  sent {tag} {plan['side']} {plan['qty']} {plan['symbol']} "
            f"-> {code} {order.get('status', str(payload)[:160])} "
            f"filled {order.get('filled_qty', '?')}")
        if code in (200, 202):
            sent += 1
        elif code == 422:
            log(f"    refused: {str(payload)[:240]}")
    log(f"cycle done: {sent}/{len(plans)} orders accepted")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true",
                        help="send orders (requires COMMIT8 env)")
    parser.add_argument("--once", action="store_true",
                        help="run one cycle (the only mode; cron drives it)")
    args = parser.parse_args(argv)
    commit8 = os.environ.get("COMMIT8", "").strip().lower()
    if args.live and not (len(commit8) == 8
                          and all(c in "0123456789abcdef" for c in commit8)):
        log("refusing --live: set COMMIT8 to the submitted commit's "
            "first 8 hex chars so orders carry the mf1 tag")
        return 2
    return run_cycle(live=args.live, commit8=commit8 or None)


if __name__ == "__main__":
    sys.exit(main())
