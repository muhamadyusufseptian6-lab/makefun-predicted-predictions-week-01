import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from strategy import Market, cluster_of, mppm_gamma10, plan_buys, plan_exits


def market(q="Trump out as President before 2027?", yes_ask=0.003, no_ask=0.998,
           yes_bid=0.002, no_bid=0.997, end_days=4.0):
    return Market(q, "X_YES.POLYMARKET", "X_NO.POLYMARKET", yes_ask, no_ask,
                  yes_bid, no_bid, end_days, 400_000.0, 100_000.0)


def test_pair_lock_buys_both_sides_equal_qty():
    m = market(yes_ask=0.40, no_ask=0.59, yes_bid=0.39, no_bid=0.58)
    orders = plan_buys([m], 100_000, {}, {}, 7)
    assert len(orders) == 2
    assert orders[0].qty == orders[1].qty
    assert all(o.reason == "pair-lock" for o in orders)


def test_no_pair_lock_when_sum_above_threshold():
    m = market(yes_ask=0.40, no_ask=0.60, yes_bid=0.39, no_bid=0.59)
    orders = plan_buys([m], 100_000, {}, {}, 7)
    assert all(o.reason != "pair-lock" for o in orders)


def test_carry_caps_total_and_cluster():
    markets = []
    for i in range(30):
        m = market(q=f"Cuba event number {i} by December 31?",
                   yes_ask=0.03, no_ask=0.97, yes_bid=0.029, no_bid=0.969)
        m.yes_symbol = f"C{i}_YES.POLYMARKET"
        m.no_symbol = f"C{i}_NO.POLYMARKET"
        markets.append(m)
    orders = plan_buys(markets, 100_000, {}, {}, 7)
    stake = sum(o.qty * o.limit_price for o in orders)
    assert stake <= 0.004 * 100_000 + 1  # geopolitical cluster cap binds first


def test_carry_skips_illiquid_and_far_expiry():
    illiquid = market()
    illiquid.liquidity = 100.0
    far = market(q="Will Gavin Newsom win the 2028 US Presidential Election?",
                 yes_ask=0.065, no_ask=0.936, yes_bid=0.063, no_bid=0.935,
                 end_days=680)
    assert plan_buys([illiquid, far], 100_000, {}, {}, 7) == []


def test_exits_take_profit_and_stop():
    positions = [
        {"symbol": "A", "qty": 100, "avg_price": 0.97},
        {"symbol": "B", "qty": 100, "avg_price": 0.95},
        {"symbol": "C", "qty": 100, "avg_price": 0.95},
    ]
    orders = plan_exits(positions, {"A": 0.999, "B": 0.60, "C": 0.96})
    assert [(o.symbol, o.reason) for o in orders] == [
        ("A", "take-profit"), ("B", "stop-loss")]


def test_cluster_detection():
    assert cluster_of("US strike on Cuba by December 31?") == "cuba"
    assert cluster_of("Will Bitcoin dip to $35,000?") == "btc"


def test_mppm_flat_is_zero_and_loss_day_hurts_more():
    assert abs(mppm_gamma10([0.0] * 8)) < 1e-9
    gain = mppm_gamma10([0.01] + [0.0] * 7)
    loss = mppm_gamma10([-0.01] + [0.0] * 7)
    assert gain > 0 > loss
    assert abs(loss) > gain  # gamma=10 asymmetry
