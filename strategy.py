"""Petir Pair-Lock Carry — pure strategy logic (stdlib only, deterministic).

One named mechanism, two sleeves:

1. Pair lock: when the YES ask plus the NO ask of the same binary market
   sums to <= 0.995, buying equal quantities of both sides locks a payout
   of $1 per pair for less than $1, whatever resolves.
2. Near-certain carry: buy the favourite side of liquid binary markets
   priced 0.90-0.996 that resolve inside (or just after) the race window.
   Favourites in prediction markets are systematically a little cheap
   (favourite-longshot bias) and their price converges to $1 as expiry
   approaches, which produces the smooth daily gains that the
   MPPM(gamma=10) score rewards, instead of one jump.

Sizing is built for gamma=10, which punishes a single bad day far more
than it rewards a single good one:
  - total exposure target 3.5% of equity (the historical check in
    backtest.py finds generic T-7d favourites overpriced, so size stays
    small and only the most certain, soonest-resolving contracts qualify),
  - at most 0.6% of equity in one market,
  - at most 0.8% of equity in one correlated cluster, 0.4% for
    geopolitical clusters (Cuba, Iran, Russia-Ukraine), whose favourites
    failed above their implied rate in the historical sample,
  - stake scaled by sqrt(1-price): nearer-certain contracts may carry a
    little more, 0.90 favourites a little less.
Exits: sell into strength at bid >= 0.999 (bank the carry, drop the tail),
cut a position whose bid falls 30% below entry (news has repriced it;
holding a broken favourite is how gamma=10 scores die).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

TOTAL_EXPOSURE = 0.035
PER_MARKET_CAP = 0.006
PER_CLUSTER_CAP = 0.008
GEO_CLUSTER_CAP = 0.004  # backtest: geopolitical favourites fail above implied
PAIR_LOCK_MAX_SUM = 0.995
FAV_MIN = 0.93
FAV_MAX = 0.997
MIN_LIQUIDITY = 20_000.0
MIN_VOLUME_24H = 15_000.0
TAKE_PROFIT_BID = 0.999
STOP_LOSS_FRAC = 0.30

_CLUSTERS = [
    ("cuba", r"cuba|diaz|maduro|venezuela"),
    ("iran", r"iran|houthi|taiz"),
    ("russia-ukraine", r"russia|ukraine|putin"),
    ("btc", r"bitcoin|satoshi"),
    ("us-politics", r"trump|hegseth|president|nomination|secretary of defense"),
    ("france-election", r"french presidential"),
    ("fed", r"\bfed\b|interest rates"),
    ("epl", r"premier league|manchester|aston villa"),
]


def cluster_of(question: str, event_id: str = "") -> str:
    """Correlated-cluster key. Keyword clusters (Cuba, Iran, BTC) win;
    otherwise the venue event_id groups mutually exclusive outcomes of
    one event (e.g. OpenAI-best-model YES and Google-best-model NO can
    both lose together, so they must share one cluster cap)."""
    q = question.lower()
    for name, pattern in _CLUSTERS:
        if re.search(pattern, q):
            return name
    if event_id:
        return "evt:" + event_id
    return "other:" + re.sub(r"[^a-z0-9]+", "-", q)[:40]


@dataclass
class Market:
    question: str
    yes_symbol: str
    no_symbol: str
    yes_ask: float
    no_ask: float
    yes_bid: float
    no_bid: float
    end_days: float  # days from now until resolution/end
    liquidity: float
    volume_24h: float
    event_id: str = ""


@dataclass
class Order:
    symbol: str
    side: str  # "buy" / "sell"
    qty: float
    limit_price: float
    reason: str


def favourite(m: Market) -> tuple[str, str, float, float]:
    """Return (side_label, symbol, ask, bid) of the favourite contract."""
    if m.yes_ask >= m.no_ask:
        return "YES", m.yes_symbol, m.yes_ask, m.yes_bid
    return "NO", m.no_symbol, m.no_ask, m.no_bid


def plan_buys(
    markets: list[Market],
    equity: float,
    held_notional: dict[str, float],
    held_cluster_notional: dict[str, float],
    race_days_left: float,
) -> list[Order]:
    """Decide this run's buy orders. held_* are current notionals in USD."""
    orders: list[Order] = []
    total_held = sum(held_notional.values())
    budget = max(0.0, TOTAL_EXPOSURE * equity - total_held)
    if budget <= 0 or equity <= 0:
        return orders

    def cap(cluster: str) -> float:
        if cluster in ("cuba", "iran", "russia-ukraine"):
            return GEO_CLUSTER_CAP * equity
        return PER_CLUSTER_CAP * equity

    cluster_room = {
        c: max(0.0, cap(c) - v) for c, v in held_cluster_notional.items()
    }

    def room(cluster: str) -> float:
        if cluster not in cluster_room:
            cluster_room[cluster] = cap(cluster)
        return cluster_room[cluster]

    # Sleeve 1: pair locks first — riskless before carry.
    for m in sorted(markets, key=lambda x: x.yes_ask + x.no_ask):
        pair_sum = m.yes_ask + m.no_ask
        if pair_sum > PAIR_LOCK_MAX_SUM or pair_sum <= 0:
            continue
        cluster = cluster_of(m.question, m.event_id)
        stake = min(PER_MARKET_CAP * equity, room(cluster), budget)
        held = held_notional.get(m.yes_symbol, 0.0) + held_notional.get(m.no_symbol, 0.0)
        stake = min(stake, max(0.0, PER_MARKET_CAP * equity - held))
        if stake < 25.0:
            continue
        qty = stake / pair_sum
        orders.append(Order(m.yes_symbol, "buy", qty, m.yes_ask, "pair-lock"))
        orders.append(Order(m.no_symbol, "buy", qty, m.no_ask, "pair-lock"))
        budget -= stake
        cluster_room[cluster] -= stake
        if budget < 25.0:
            return orders

    # Sleeve 2: near-certain carry, resolving soon, liquid, diversified.
    candidates = []
    for m in markets:
        label, symbol, ask, bid = favourite(m)
        if not (FAV_MIN <= ask <= FAV_MAX):
            continue
        if m.end_days < 0.25 or m.end_days > race_days_left + 5.0:
            continue
        if m.liquidity < MIN_LIQUIDITY or m.volume_24h < MIN_VOLUME_24H:
            continue
        if ask - bid > 0.03:  # wide book: the ask is not a real price
            continue
        # Score: carry per day of tail risk. Higher price + sooner expiry
        # = smoother convergence; sqrt keeps 0.99s from crowding out 0.93s.
        score = (1.0 - ask) / ask / max(m.end_days, 0.5) ** 0.5
        candidates.append((score, m, label, symbol, ask))
    candidates.sort(key=lambda x: -x[0])

    for score, m, label, symbol, ask in candidates:
        if budget < 25.0:
            break
        cluster = cluster_of(m.question, m.event_id)
        scale = min(1.6, max(0.35, math.sqrt((1.0 - ask) / 0.03)))
        stake = PER_MARKET_CAP * equity * scale
        stake = min(stake, room(cluster), budget)
        stake = min(stake, max(0.0, PER_MARKET_CAP * equity * 1.6 - held_notional.get(symbol, 0.0)))
        if stake < 25.0:
            continue
        qty = stake / ask
        orders.append(Order(symbol, "buy", qty, ask, f"carry-{label.lower()}"))
        budget -= stake
        cluster_room[cluster] -= stake
    return orders


def plan_exits(
    positions: list[dict],
    bids: dict[str, float],
) -> list[Order]:
    """positions: dicts with symbol, qty, avg_price. bids: symbol -> bid."""
    orders: list[Order] = []
    for pos in positions:
        symbol = pos["symbol"]
        qty = float(pos["qty"])
        avg = float(pos.get("avg_price") or 0.0)
        bid = bids.get(symbol)
        if qty <= 0 or bid is None:
            continue
        if bid >= TAKE_PROFIT_BID:
            orders.append(Order(symbol, "sell", qty, bid, "take-profit"))
        elif avg > 0 and bid <= avg * (1.0 - STOP_LOSS_FRAC):
            orders.append(Order(symbol, "sell", qty, bid, "stop-loss"))
    return orders


def mppm_gamma10(daily_returns: list[float]) -> float:
    """Annualized MPPM(gamma=10), 365 periods/year, as the scorer defines."""
    if not daily_returns:
        return 0.0
    g = [max(1.0 + r, 1e-9) ** -9 for r in daily_returns]
    return 365.0 / -9.0 * math.log(sum(g) / len(g))
