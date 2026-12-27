"""Honest checks for the carry sleeve (stdlib only, public data).

1. Historical: resolved Polymarket markets (Gamma, closed=true). For each,
   take the YES price 7 days before its end date (CLOB prices-history,
   daily fidelity), buy the favourite side if it was priced 0.90-0.995,
   hold to settlement. Report win rate vs implied probability and return
   per dollar, overall and split by resolution month (>=3 windows).
2. Sizing simulation: Monte Carlo of a diversified favourite basket under
   three assumptions about the favourite-longshot edge, scored with the
   race's own MPPM(gamma=10) over 8 daily splits, across total-exposure
   levels. This is what sets TOTAL_EXPOSURE in strategy.py.

Usage: python3 backtest.py [--history] [--sim]
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import statistics
import subprocess
import sys
from collections import defaultdict

from strategy import mppm_gamma10


def curl_json(url: str):
    out = subprocess.run(["curl", "-sS", "--max-time", "60", url],
                         capture_output=True, text=True)
    try:
        return json.loads(out.stdout)
    except Exception:
        return None


def history() -> None:
    markets = []
    for offset in range(0, 600, 100):
        page = curl_json(
            "https://gamma-api.polymarket.com/markets?closed=true&limit=100"
            f"&offset={offset}&order=volumeNum&ascending=false")
        if isinstance(page, list):
            markets += page
    rows = []
    for m in markets:
        try:
            prices = [float(p) for p in json.loads(m["outcomePrices"])]
            tokens = json.loads(m["clobTokenIds"])
            if sorted(prices) != [0.0, 1.0]:
                continue
            end = dt.datetime.fromisoformat(m["endDate"].replace("Z", "+00:00"))
            hist = (curl_json(
                f"https://clob.polymarket.com/prices-history?market={tokens[0]}"
                "&interval=max&fidelity=1440") or {}).get("history", [])
            target = (end - dt.timedelta(days=7)).timestamp()
            cand = [h for h in hist if h["t"] <= target]
            if not cand:
                continue
            p7 = cand[-1]["p"]
            fav = max(p7, 1 - p7)
            won = (prices[0] == 1.0) if p7 >= 0.5 else (prices[0] == 0.0)
            rows.append({"end": m["endDate"][:10], "fav": fav, "won": won})
        except Exception:
            continue
    print(f"resolved markets with T-7d price: {len(rows)}")
    for lo, hi in [(0.85, 0.90), (0.90, 0.95), (0.95, 0.99), (0.90, 0.995)]:
        sel = [r for r in rows if lo <= r["fav"] < hi]
        if not sel:
            continue
        ret = sum((1 - r["fav"]) / r["fav"] if r["won"] else -1 for r in sel) / len(sel)
        print(f"fav {lo}-{hi}: n={len(sel)} win={sum(r['won'] for r in sel)/len(sel):.3f} "
              f"implied={sum(r['fav'] for r in sel)/len(sel):.3f} ret/$={ret:.4f}")
    windows = defaultdict(list)
    for r in rows:
        if 0.90 <= r["fav"] < 0.995:
            windows[r["end"][:7]].append(r)
    for month in sorted(windows):
        sel = windows[month]
        ret = sum((1 - r["fav"]) / r["fav"] if r["won"] else -1 for r in sel) / len(sel)
        print(f"window {month}: n={len(sel)} win={sum(r['won'] for r in sel)/len(sel):.3f} ret/$={ret:.4f}")


def sim() -> None:
    random.seed(7)
    prices = [0.9955, 0.951, 0.9725, 0.955, 0.93, 0.995, 0.9055, 0.9915,
              0.9965, 0.992, 0.9975, 0.885, 0.9965, 0.9925, 0.968, 0.9585,
              0.9825, 0.9325, 0.9985, 0.9935, 0.9985, 0.997, 0.933, 0.9955]
    for edge_k in (1.0, 0.7, 0.5):  # true fail prob = k * implied fail prob
        for exposure in (0.02, 0.04, 0.08, 0.12, 0.20):
            vals = []
            for _ in range(4000):
                rets = [0.0] * 8
                stake = exposure / len(prices)
                for p in prices:
                    if random.random() < edge_k * (1 - p):
                        rets[random.randrange(1, 7)] -= stake
                    else:
                        gain = stake * (1 - p) / p
                        for d in range(1, 7):
                            rets[d] += gain / 6
                vals.append(mppm_gamma10(rets))
            vals.sort()
            print(f"k={edge_k} exposure={exposure:.0%} mean={statistics.mean(vals):.3f} "
                  f"median={vals[len(vals)//2]:.3f} p10={vals[len(vals)//10]:.3f} "
                  f"P(MPPM>0)={sum(v > 0 for v in vals)/len(vals):.2f}")


if __name__ == "__main__":
    if "--history" in sys.argv or len(sys.argv) == 1:
        history()
    if "--sim" in sys.argv or len(sys.argv) == 1:
        sim()
