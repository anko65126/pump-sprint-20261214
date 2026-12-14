"""Momentum-filtered paper bot for the pump.fun 6h replay.

Most new coins die quietly, so this bot does not buy at creation.  It
watches each fresh curve and only buys once the price has climbed at
least 60% from creation on at least six trades while the curve still
holds real SOL reserves -- evidence that other buyers showed up.
Stakes are small (0.04 SOL) and spread over many coins.  Positions
are sold in full on a doubling, on a 45% fall from the entry price,
or after roughly 1,500 slots without either, so capital recycles
instead of riding dead curves to the flatten.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

STAKE = 40_000_000          # 0.04 SOL
MIN_BUY = 5_000_000         # 0.005 SOL
RISE_NUM, RISE_DEN = 8, 5   # price >= 1.6x creation price
MIN_TRADES = 6
TAKE_NUM, TAKE_DEN = 2, 1   # sell at 2x entry price
STOP_NUM, STOP_DEN = 11, 20  # sell at 0.55x entry price
MAX_HOLD_SLOTS = 1200  # ~8 minutes of slots; dead curves rarely revive
SLIPPAGE = 3000

born = {}       # mint -> (creation price numerator, denominator, slot)
entered = {}    # mint -> (entry price numerator, denominator, slot)
done = set()    # mints never to buy (bought already or too old)


def price(curve):
    if curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves, curve.virtual_token_reserves


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots_left = caps["max_open_positions"] - state.committed_position_count()
    orders = []
    room = caps["max_orders_per_batch"]

    for e in batch["events"]:
        if e["event"] == "CreateEvent":
            curve = state.curves.get(e["mint"])
            p = price(curve) if curve else None
            if p:
                born[e["mint"]] = (p[0], p[1], state.slot)

    # Exits first, so a sell frees its slot for a later batch.
    for mint, holding in list(state.positions.items()):
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        p = price(curve)
        entry = entered.get(mint)
        if p is None or entry is None:
            continue
        # Compare p against entry with cross-multiplication.
        lhs = p[0] * entry[1]
        rhs = entry[0] * p[1]
        take = lhs * TAKE_DEN >= rhs * TAKE_NUM
        stop = lhs * STOP_DEN <= rhs * STOP_NUM
        stale = state.slot - entry[2] >= MAX_HOLD_SLOTS
        if (take or stop or stale) and len(orders) < room:
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SLIPPAGE,
            })
            done.add(mint)

    # Entries: fresh curves with a real climb behind them.
    for mint, (cq, ct, born_slot) in list(born.items()):
        if len(orders) >= room or slots_left <= 0:
            break
        if mint in done or mint in state.positions:
            continue
        if state.slot - born_slot > 900:
            done.add(mint)
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or curve.trades < MIN_TRADES:
            continue
        p = price(curve)
        if p is None:
            continue
        if p[0] * ct * RISE_DEN < cq * p[1] * RISE_NUM:
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, STAKE)
        if amount < MIN_BUY or free < amount + tx:
            continue
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE,
        })
        entered[mint] = (p[0], p[1], state.slot)
        done.add(mint)
        free -= amount + tx
        slots_left -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
