"""BTC Race 24h bot v2 -- Akun 2 (@wantorieta15).

Selective Donchian breakout, long only, one asset (CBBTC).

Idea, learned from honest backtests over the frozen dev window plus twelve
other 24h BTC windows (Binance BTCUSDT 1m, same fill model): 1-minute noise
is ~5 bps while a full-size round trip costs ~33 bps, so fast signals just
bleed fees. The bot therefore trades rarely and only on a confirmed
multi-hour breakout, and stays in cash the rest of the time.

Rules (all integer math on raw price units, no floats, no clock, no
randomness -- the bot is a pure function of the bars and the account):

* Strong entry: flat, at least 240 prior bars, close above the highest high
  of the previous 240 bars by 0.2% -> buy with all cash.
* Scout entry: flat, no fill has ever landed yet (cash still exactly the
  starting cash and no position -- read from the account, never from a
  fill log), from bar 600 on, close above the highest high of the previous
  120 bars by 0.05% -> buy 25% of cash. If the strong signal then fires
  while the scout is held, top the position up to full size.
* Late entry: flat, still no fill ever, from bar 1200 on, close above the
  highest high of the previous 120 bars -> buy 10% of cash. This only
  exists so the entry always clears the 1-trade guardrail, at tiny risk.
* Exits (checked after the top-up test): close below the lowest low of the
  previous 120 bars, or 1.2% below the peak close since entry (trailing),
  or 1.5% below the entry price (hard stop) -> sell the whole position.

Position state is rebuilt from the account of every batch (cash, positions,
equity): the bot never trusts its own memory of fills. Entry price comes
from the account's cost/qty and the hello scales; the peak is the highest
close seen while the account shows a position.

Protocol: agent-fun/bars-replay/v1, implemented here directly from the
kit's protocol schema with the standard library only. One reply per batch,
echoing its seq; orders fill at the next bar's open.
"""

import json
import sys

SYMBOL = "CBBTC"

# Strategy constants.
N_HI = 240          # lookback for the strong breakout (bars)
N_LO = 120          # lookback for the exit low (bars)
N_SCOUT = 120       # lookback for the scout / late entries (bars)
STRONG_BUF_NUM = 1002   # strong entry: close > hi240 * 1002 / 1000
STRONG_BUF_DEN = 1000
SCOUT_BUF_NUM = 10005   # scout entry: close > hi120 * 10005 / 10000
SCOUT_BUF_DEN = 10000
SCOUT_FROM = 600    # earliest bar index for the scout entry (history length)
LATE_FROM = 1200    # earliest bar index for the late entry (history length)
SCOUT_NUM = 1       # scout size: 1/4 of cash
SCOUT_DEN = 4
LATE_NUM = 1        # late size: 1/10 of cash
LATE_DEN = 10
TRAIL_NUM = 9880    # trailing stop: close <= peak * 9880 / 10000 (-1.2%)
HARD_NUM = 9850     # hard stop: close <= entry * 9850 / 10000 (-1.5%)
STOP_DEN = 10000
MAX_SLIPPAGE_BPS = 300


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.start_cash = int(hello["capital"]["quote_units"])
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        sym = None
        for s in hello["symbols"]:
            if s["symbol"] == SYMBOL:
                sym = s
                break
        if sym is None:
            raise ValueError("symbol %s not in hello universe" % SYMBOL)
        self.price_scale = int(sym["price_scale"])
        self.qty_scale = int(sym["qty_scale"])
        self.highs = []   # raw-price ints, one per bar seen
        self.lows = []
        self.closes = []
        self.peak = None  # highest close while the account shows a position
        self.next_id = 1

    def _client_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def _entry_price(self, holding):
        """Average entry price (raw units) from the account's cost/qty."""
        qty = int(holding["qty"])
        cost = int(holding["cost_quote_units"])
        if qty <= 0:
            return None
        return cost * 10 ** (self.qty_scale + self.price_scale) // (
            qty * 10 ** self.quote_scale
        )

    def _position_value(self, qty, close):
        return qty * close * 10 ** self.quote_scale // (
            10 ** (self.qty_scale + self.price_scale)
        )

    def _buy(self, notional, cash, equity, held_value):
        """A buy order capped by cash, the weight cap and the min notional."""
        room = self.max_weight_bps * equity // 10000 - held_value
        if room < 0:
            room = 0
        amount = notional
        if amount > cash:
            amount = cash
        if amount > room:
            amount = room
        if amount < self.min_notional:
            return None
        return {
            "side": "buy",
            "client_id": self._client_id(),
            "symbol": SYMBOL,
            "notional_quote_units": str(amount),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _sell(self, qty):
        return {
            "side": "sell",
            "client_id": self._client_id(),
            "symbol": SYMBOL,
            "qty": str(qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def on_batch(self, batch):
        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        holding = None
        for p in account.get("positions", []):
            if p.get("symbol") == SYMBOL:
                holding = p
                break
        if bar is None:
            # No bar for our symbol this minute: nothing to decide on.
            return []
        close = int(bar["c"])
        self.highs.append(int(bar["h"]))
        self.lows.append(int(bar["l"]))
        self.closes.append(close)
        n = len(self.closes)

        # Position state, rebuilt from this batch's account only.
        if holding is None:
            self.peak = None
            held_qty = 0
            held_value = 0
            entry = None
        else:
            held_qty = int(holding["qty"])
            held_value = self._position_value(held_qty, close)
            entry = self._entry_price(holding)
            if self.peak is None:
                self.peak = entry
            if close > self.peak:
                self.peak = close

        # A fill has ever landed iff the account moved from its start:
        # cash differs from the starting cash, or a position is held.
        ever_traded = holding is not None or cash != self.start_cash

        strong = False
        hi240 = None
        if n > N_HI:
            hi240 = max(self.highs[-N_HI - 1:-1])
            strong = close * STRONG_BUF_DEN > hi240 * STRONG_BUF_NUM
        lo120 = None
        hi120 = None
        if n > N_LO:
            lo120 = min(self.lows[-N_LO - 1:-1])
            hi120 = max(self.highs[-N_SCOUT - 1:-1])

        orders = []
        if holding is not None:
            # Top a partial (scout) position up on the strong signal.
            if held_value * 2 < equity and strong:
                order = self._buy(cash, cash, equity, held_value)
                if order is not None:
                    orders.append(order)
                    return orders
            # Exits: 120-bar low break, trailing stop, hard stop.
            if (
                (lo120 is not None and close < lo120)
                or (self.peak is not None and close * STOP_DEN <= self.peak * TRAIL_NUM)
                or (entry is not None and close * STOP_DEN <= entry * HARD_NUM)
            ):
                orders.append(self._sell(held_qty))
            return orders

        # Flat: entries.
        if strong:
            order = self._buy(cash, cash, equity, 0)
            if order is not None:
                orders.append(order)
            return orders
        if not ever_traded and hi120 is not None:
            if n > SCOUT_FROM and close * SCOUT_BUF_DEN > hi120 * SCOUT_BUF_NUM:
                order = self._buy(cash * SCOUT_NUM // SCOUT_DEN, cash, equity, 0)
                if order is not None:
                    orders.append(order)
                return orders
            if n > LATE_FROM and close > hi120:
                order = self._buy(cash * LATE_NUM // LATE_DEN, cash, equity, 0)
                if order is not None:
                    orders.append(order)
                return orders
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        mtype = msg.get("type")
        if mtype == "hello":
            bot = Bot(msg)
        elif mtype == "batch":
            if bot is None:
                out.write(
                    json.dumps(
                        {"type": "reply", "seq": msg["seq"], "orders": []},
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                out.flush()
                continue
            orders = bot.on_batch(msg)
            if len(orders) > bot.max_orders:
                orders = orders[: bot.max_orders]
            out.write(
                json.dumps(
                    {"type": "reply", "seq": msg["seq"], "orders": orders},
                    separators=(",", ":"),
                )
                + "\n"
            )
            out.flush()
        elif mtype == "done":
            break
        else:
            # Unknown message: stay silent on stdout (protocol lines only).
            continue


if __name__ == "__main__":
    main()
