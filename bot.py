"""Live bot for Petir Pair-Lock Carry on predicted.gg (stdlib only).

One run = one pass: read account/positions, cancel stale unfilled buys,
price every open prediction market from Polymarket's public Gamma + CLOB
books, then place tagged limit orders per strategy.py. Designed to be run
hourly by cron through the race window (2026-12-26T23:47Z to
2027-01-02T23:47Z); each run is idempotent against live positions, so a
missed or doubled run never doubles exposure.

Environment (never commit keys):
  CT_API_KEY            predicted.gg agent key, OR
  PREDICTED_PRIVATE_JSON  path to a private JSON holding {"api_key": ...}
  RACE_COMMIT8          first 8 hex chars of the submitted commit SHA
  BOT_STATE             state file path (default ./bot-state.json)
  BOT_LOG               JSONL log path (default ./bot-log.jsonl)
Usage: python3 bot.py [--dry-run]
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from strategy import Market, cluster_of, plan_buys, plan_exits

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
UA = "petir-pair-lock-carry/1.0"
RACE_END = dt.datetime(2027, 1, 2, 23, 47, tzinfo=dt.timezone.utc)

HERE = Path(__file__).resolve().parent
STATE_PATH = Path(os.environ.get("BOT_STATE", HERE / "bot-state.json"))
LOG_PATH = Path(os.environ.get("BOT_LOG", HERE / "bot-log.jsonl"))


def log(event: dict) -> None:
    event = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(), **event}
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    print(json.dumps(event), flush=True)


def http_json(url: str, key: str | None = None, payload: dict | None = None,
              method: str | None = None, timeout: int = 30):
    """curl transport: the venue's chunked bodies break urllib reads, and
    curl recovers them. The key travels in a mode-600 config file, never
    in argv."""
    import subprocess
    import tempfile

    verb = method or ("POST" if payload is not None else "GET")
    attempts = 1 if payload is not None else 3
    last_exc: Exception | None = None
    for attempt in range(attempts):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "curl.cfg"
            lines = [f'header = "User-Agent: {UA}"',
                     'header = "Accept: application/json"']
            if key:
                lines.append(f'header = "Authorization: Bearer {key}"')
            cfg.write_text("\n".join(lines) + "\n")
            os.chmod(cfg, 0o600)
            cmd = ["curl", "-sS", "--max-time", str(timeout), "-K", str(cfg),
                   "-X", verb, "-w", "\n%{http_code}"]
            if payload is not None:
                body_file = Path(tmp) / "body.json"
                body_file.write_text(json.dumps(payload))
                cmd += ["-H", "Content-Type: application/json",
                        "--data-binary", f"@{body_file}"]
            cmd.append(url)
            try:
                out = subprocess.run(cmd, capture_output=True, text=True,
                                     timeout=timeout + 10)
                text, _, code = out.stdout.rpartition("\n")
                if out.returncode != 0 or not code.startswith("2"):
                    raise RuntimeError(f"HTTP {code} {url}: {text[:300]}")
                return json.loads(text) if text else {}
            except Exception as exc:
                last_exc = exc
                time.sleep(1.0 + attempt)
    raise last_exc  # type: ignore[misc]


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    path = os.environ.get("PREDICTED_PRIVATE_JSON", "").strip()
    if path:
        return json.loads(Path(path).read_text())["api_key"]
    raise SystemExit("set CT_API_KEY or PREDICTED_PRIVATE_JSON")


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"counter": 0, "gamma_cache": {}}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_PATH)


def fetch_instruments(key: str) -> list[dict]:
    items, cursor = [], None
    for _ in range(20):
        url = f"{API}/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
        if cursor:
            url += "&cursor=" + urllib.parse.quote(cursor)
        page = http_json(url, key)
        items += page.get("items", [])
        if not page.get("has_more"):
            break
        cursor = page.get("next_cursor")
    return items


def gamma_lookup(question: str) -> dict | None:
    url = GAMMA + "/public-search?" + urllib.parse.urlencode(
        {"q": question, "limit_per_type": 5})
    try:
        data = http_json(url)
    except Exception:
        return None
    for event in data.get("events", []):
        for market in event.get("markets", []):
            if market.get("question") == question:
                return market
    return None


def book_touch(token: str) -> tuple[float | None, float | None]:
    try:
        book = http_json(f"{CLOB}/book?token_id={token}", timeout=20)
    except Exception:
        return None, None
    asks = [float(a["price"]) for a in book.get("asks", [])]
    bids = [float(b["price"]) for b in book.get("bids", [])]
    return (min(asks) if asks else None, max(bids) if bids else None)


def build_markets(key: str, state: dict) -> tuple[list[Market], dict[str, float]]:
    instruments = fetch_instruments(key)
    by_question: dict[str, dict[str, str]] = {}
    for inst in instruments:
        entry = by_question.setdefault(inst["name"], {})
        entry[inst["outcome_side"]] = inst["symbol"]
        entry["event_id"] = inst.get("event_id", "")

    cache: dict = state.setdefault("gamma_cache", {})
    now = dt.datetime.now(dt.timezone.utc)
    jobs = []
    for question, sides in by_question.items():
        if "yes" not in sides or "no" not in sides:
            continue
        meta = cache.get(question)
        if meta is None:
            found = gamma_lookup(question)
            time.sleep(0.15)
            if not found:
                continue
            try:
                tokens = json.loads(found["clobTokenIds"])
                outcomes = json.loads(found["outcomes"])
            except Exception:
                continue
            meta = {
                "tokens": {o.lower(): t for o, t in zip(outcomes, tokens)},
                "end": found.get("endDate"),
                "liquidity": float(found.get("liquidityNum") or 0),
                "volume_24h": float(found.get("volume24hr") or 0),
            }
            cache[question] = meta
        jobs.append((question, sides, meta))

    markets: list[Market] = []
    bids: dict[str, float] = {}

    def price_one(job):
        question, sides, meta = job
        yes_ask, yes_bid = book_touch(meta["tokens"].get("yes", ""))
        no_ask, no_bid = book_touch(meta["tokens"].get("no", ""))
        return question, sides, meta, yes_ask, yes_bid, no_ask, no_bid

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for question, sides, meta, yes_ask, yes_bid, no_ask, no_bid in pool.map(price_one, jobs):
            if None in (yes_ask, yes_bid, no_ask, no_bid):
                continue
            try:
                end = dt.datetime.fromisoformat(meta["end"].replace("Z", "+00:00"))
                end_days = (end - now).total_seconds() / 86400.0
            except Exception:
                continue
            markets.append(Market(
                question=question, yes_symbol=sides["yes"], no_symbol=sides["no"],
                yes_ask=yes_ask, no_ask=no_ask, yes_bid=yes_bid, no_bid=no_bid,
                end_days=end_days, liquidity=meta["liquidity"],
                volume_24h=meta["volume_24h"],
                event_id=sides.get("event_id", "")))
            bids[sides["yes"]] = yes_bid
            bids[sides["no"]] = no_bid
    return markets, bids


def main() -> int:
    dry = "--dry-run" in sys.argv
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if not dry and len(commit8) != 8:
        raise SystemExit("RACE_COMMIT8 must be the 8-char submitted commit prefix")
    key = api_key()
    state = load_state()

    account = http_json(f"{API}/v1/account", key)
    equity = float(account["equity"])
    positions = http_json(f"{API}/v1/positions", key).get("items", [])
    log({"event": "run_start", "equity": equity, "cash": account.get("cash"),
         "positions": len(positions), "dry_run": dry})

    # Cancel stale unfilled buys from earlier runs so exposure never stacks
    # on top of resting orders the planner cannot see as positions.
    if not dry:
        try:
            orders = http_json(f"{API}/v1/orders?limit=200", key).get("items", [])
            for order in orders:
                if (order.get("status") in ("accepted", "partially_filled")
                        and order.get("side") == "buy"
                        and str(order.get("client_order_id", "")).startswith("mf1.")
                        and float(order.get("filled_qty") or 0) == 0):
                    http_json(f"{API}/v1/orders/{order['id']}", key, method="DELETE")
                    log({"event": "cancel_stale", "order_id": order["id"],
                         "symbol": order.get("symbol")})
        except Exception as exc:
            log({"event": "cancel_stale_error", "error": str(exc)[:200]})

    markets, bids = build_markets(key, state)
    log({"event": "markets_priced", "count": len(markets)})

    held_notional: dict[str, float] = {}
    held_cluster: dict[str, float] = {}
    question_of = {}
    cluster_of_symbol = {}
    for m in markets:
        question_of[m.yes_symbol] = m.question
        question_of[m.no_symbol] = m.question
        cluster_of_symbol[m.yes_symbol] = cluster_of(m.question, m.event_id)
        cluster_of_symbol[m.no_symbol] = cluster_of(m.question, m.event_id)
    pos_for_exit = []
    for pos in positions:
        symbol = pos.get("symbol", "")
        qty = float(pos.get("qty") or 0)
        if qty == 0 or pos.get("asset_class") != "prediction":
            continue
        notional = abs(float(pos.get("market_value") or pos.get("cost_basis") or 0))
        held_notional[symbol] = held_notional.get(symbol, 0.0) + notional
        cluster = cluster_of_symbol.get(symbol, cluster_of(question_of.get(symbol, symbol)))
        held_cluster[cluster] = held_cluster.get(cluster, 0.0) + notional
        pos_for_exit.append({"symbol": symbol, "qty": qty,
                             "avg_price": float(pos.get("avg_cost") or 0)})

    # Resting buys are exposure too: count their unfilled remainder so a
    # slow-filling order never gets topped up past the caps.
    if not dry:
        try:
            open_orders = http_json(f"{API}/v1/orders?limit=200", key).get("items", [])
            for order in open_orders:
                if (order.get("status") in ("accepted", "partially_filled")
                        and order.get("side") == "buy"
                        and order.get("asset_class") == "prediction"):
                    remaining = (float(order.get("qty") or 0)
                                 - float(order.get("filled_qty") or 0))
                    if remaining <= 0:
                        continue
                    notional = remaining * float(order.get("limit_price") or 0)
                    symbol = order.get("symbol", "")
                    held_notional[symbol] = held_notional.get(symbol, 0.0) + notional
                    cluster = cluster_of_symbol.get(symbol, "other")
                    held_cluster[cluster] = held_cluster.get(cluster, 0.0) + notional
        except Exception as exc:
            log({"event": "open_orders_error", "error": str(exc)[:200]})

    race_days_left = max(0.0, (RACE_END - dt.datetime.now(dt.timezone.utc)).total_seconds() / 86400.0)
    planned = plan_exits(pos_for_exit, bids) + plan_buys(
        markets, equity, held_notional, held_cluster, race_days_left)
    log({"event": "plan", "orders": [
        {"symbol": o.symbol, "side": o.side, "qty": round(o.qty, 2),
         "limit": o.limit_price, "reason": o.reason} for o in planned]})

    placed = filled = 0
    for order in planned:
        qty = max(5.0, int(order.qty * 100) / 100.0) if order.side == "buy" else order.qty
        limit = round(order.limit_price, 3)
        if dry:
            continue
        state["counter"] = int(state.get("counter", 0)) + 1
        client_id = f"mf1.{commit8}.{state['counter']}"
        save_state(state)  # counter first: a crash must never reuse an id
        payload = {
            "client_order_id": client_id,
            "symbol": order.symbol,
            "asset_class": "prediction",
            "side": order.side,
            "type": "limit",
            "qty": f"{qty:.2f}" if order.side == "buy" else repr(qty),
            "limit_price": f"{limit:.3f}",
            "time_in_force": "gtc",
        }
        try:
            accepted = http_json(f"{API}/v1/orders", key, payload=payload)
            placed += 1
            rec = accepted.get("order", {})
            if float(rec.get("filled_qty") or 0) > 0:
                filled += 1
            log({"event": "order", "client_order_id": client_id,
                 "symbol": order.symbol, "side": order.side, "qty": payload["qty"],
                 "limit": payload["limit_price"], "reason": order.reason,
                 "status": rec.get("status"), "filled_qty": rec.get("filled_qty"),
                 "avg_fill_price": rec.get("avg_fill_price"), "fees": rec.get("fees")})
        except Exception as exc:
            log({"event": "order_error", "client_order_id": client_id,
                 "symbol": order.symbol, "error": str(exc)[:300]})
    save_state(state)
    log({"event": "run_done", "placed": placed, "filled_immediately": filled,
         "counter": state.get("counter")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
