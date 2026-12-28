#!/usr/bin/env python3
"""Bind-by-receipt for predicted-perps-week-01 (fresh agent).

The make.fun binder proves this repo controls the predicted.gg agent
by checking a signed order receipt whose client_order_id is a nonce
derived from the bounty slug, the make.fun account id and the agent
id:  mf1: + base32(sha256("makefun predicted bind v1\\n" + slug +
"\\n" + account_id + "\\n" + agent_id))[:40], lowercase, unpadded.

The bind order itself is a resting limit buy far below the touch
(BTC-USD spot, qty 0.0001 @ 1, gtc) so it is accepted, signed, and
never fills — it is not a trade and does not touch the perps book.
Re-running is idempotent: the same client_order_id replays the
original receipt.  Writes PREDICTED.json at the repo root.

Usage: MAKEFUN_ACCOUNT_ID=<account uuid> python3 bind.py
The API key is read from ~/.predicted/agent-perps-week2.json and is
never printed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from bot import CRED_FILE, Venue, load_api_key, log

SLUG = "predicted-perps-week-01"
ROOT = Path(__file__).resolve().parent


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
        .encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


def main() -> int:
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        log("set MAKEFUN_ACCOUNT_ID to the make.fun account uuid")
        return 2
    creds = json.loads(CRED_FILE.read_text())
    nonce = bind_nonce(SLUG, account_id, creds["agent_id"])
    assert len(nonce) == 44, nonce
    status, payload = Venue(load_api_key()).place_order({
        "client_order_id": nonce, "symbol": "BTC-USD",
        "asset_class": "crypto", "side": "buy", "type": "limit",
        "time_in_force": "gtc", "qty": "0.0001", "limit_price": "1"})
    if status not in (200, 202):
        log(f"bind refused {status} {str(payload)[:300]}")
        return 1
    order, receipt = payload["order"], payload["receipt"]
    out = ROOT / "PREDICTED.json"
    out.write_text(json.dumps(
        {"handle": creds["handle"], "order": order, "receipt": receipt},
        indent=2) + "\n")
    log(f"bind ok handle={creds['handle']} order={order['id']} "
        f"filled={order['filled_qty']} receipt_sig="
        f"{'present' if receipt.get('signature') else 'MISSING'} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
