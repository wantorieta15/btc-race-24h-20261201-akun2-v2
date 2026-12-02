"""BTC Race 24h bot v2 -- Akun 2 (@wantorieta15), revisi struktural.

Strategi yang sama persis dengan versi builder: breakout Donchian yang
selektif, long only, satu aset (CBBTC). Revisi ini hanya menata ulang
kode -- kelas strategi, jendela harga, snapshot akun, dan tabel dispatch
untuk tier entry -- tanpa mengubah satu pun angka, urutan hitung, atau
teks yang masuk ke action log.

Gagasan: noise 1 menit (~5 bps) jauh lebih kecil daripada biaya satu
round trip penuh (~33 bps), jadi bot hanya masuk pada breakout multi-jam
yang terkonfirmasi dan diam dalam cash di luar itu.

Aturan (semua integer math pada harga mentah; tanpa clock, tanpa
randomness, tanpa network -- bot adalah fungsi murni dari bar dan akun):

* Strong: flat, >240 bar sebelumnya, close di atas high 240 bar +0,2%
  -> beli dengan seluruh cash.
* Scout: flat, belum pernah ada fill (dibaca dari akun, bukan dari log
  fill), dari bar 600, close di atas high 120 bar +0,05% -> beli 25%
  cash. Bila sinyal strong muncul saat scout dipegang, posisi ditambah
  sampai penuh.
* Late: flat, masih belum pernah ada fill, dari bar 1200, close di atas
  high 120 bar -> beli 10% cash. Penjamin guardrail 1 trade.
* Exit (dicek sesudah uji top-up): close di bawah low 120 bar, atau
  1,2% di bawah peak close sejak entry (trailing), atau 1,5% di bawah
  harga entry (hard stop) -> jual seluruh posisi.

State posisi dibangun ulang dari `account` tiap batch. Harga entry dari
cost/qty akun; peak adalah close tertinggi selama akun menunjukkan
posisi. Protokol agent-fun/bars-replay/v1 ditulis sendiri di sini,
stdlib saja.
"""

import json
import sys

SYMBOL = "CBBTC"
MAX_SLIPPAGE_BPS = 300


class StrategyConfig:
    """Semua parameter strategi; nilainya dipertahankan persis.

    Kelas biasa, bukan dataclass: build python3.13 di VM ini tidak
    punya lib-dynload (tidak ada _opcode), sehingga `dataclasses`
    gagal diimpor (menarik inspect/dis/opcode). Stdlib yang dipakai
    dibatasi pada yang terbukti jalan di build ini (json, sys).
    """

    def __init__(
        self,
        strong_lookback=240,
        exit_lookback=120,
        scout_lookback=120,
        strong_buf_num=1002,
        strong_buf_den=1000,
        scout_buf_num=10005,
        scout_buf_den=10000,
        scout_from=600,
        late_from=1200,
        scout_num=1,
        scout_den=4,
        late_num=1,
        late_den=10,
        trail_num=9880,
        hard_num=9850,
        stop_den=10000,
    ):
        self.strong_lookback = strong_lookback
        self.exit_lookback = exit_lookback
        self.scout_lookback = scout_lookback
        self.strong_buf_num = strong_buf_num
        self.strong_buf_den = strong_buf_den
        self.scout_buf_num = scout_buf_num
        self.scout_buf_den = scout_buf_den
        self.scout_from = scout_from
        self.late_from = late_from
        self.scout_num = scout_num
        self.scout_den = scout_den
        self.late_num = late_num
        self.late_den = late_den
        self.trail_num = trail_num
        self.hard_num = hard_num
        self.stop_den = stop_den


CONFIG = StrategyConfig()


class PriceWindow:
    """Jendela harga mentah (satu entri per bar yang dilihat)."""

    def __init__(self):
        self.highs = []
        self.lows = []
        self.closes = []

    def append(self, bar):
        self.highs.append(int(bar["h"]))
        self.lows.append(int(bar["l"]))
        self.closes.append(int(bar["c"]))

    def __len__(self):
        return len(self.closes)

    def high_before(self, lookback):
        """High tertinggi dari `lookback` bar sebelum bar terakhir."""
        return max(self.highs[-lookback - 1:-1])

    def low_before(self, lookback):
        """Low terendah dari `lookback` bar sebelum bar terakhir."""
        return min(self.lows[-lookback - 1:-1])


class PositionSnapshot:
    """State posisi yang dibangun ulang dari satu batch `account`."""

    def __init__(
        self, cash, equity, holding, held_qty=0, held_value=0,
        entry=None, ever_traded=False,
    ):
        self.cash = cash
        self.equity = equity
        self.holding = holding
        self.held_qty = held_qty
        self.held_value = held_value
        self.entry = entry
        self.ever_traded = ever_traded

    @classmethod
    def from_account(cls, account, start_cash, price_fn, value_fn):
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        holding = None
        for position in account.get("positions", []):
            if position.get("symbol") == SYMBOL:
                holding = position
                break
        snap = cls(cash=cash, equity=equity, holding=holding)
        snap.ever_traded = holding is not None or cash != start_cash
        if holding is not None:
            snap.held_qty = int(holding["qty"])
            # Nilai posisi dihitung pada close bar berjalan oleh pemanggil
            # lewat value_fn; disimpan di sini setelah close diketahui.
            snap.entry = price_fn(holding)
        return snap


class Signals:
    """Sinyal bar berjalan: breakout kuat, high/low 120 bar."""

    def __init__(self, strong=False, hi240=None, lo120=None, hi120=None):
        self.strong = strong
        self.hi240 = hi240
        self.lo120 = lo120
        self.hi120 = hi120


class OrderFactory:
    """Membangun order; client id hanya dipakai bila order jadi dibuat."""

    def __init__(self, min_notional, max_weight_bps):
        self.min_notional = min_notional
        self.max_weight_bps = max_weight_bps
        self.next_id = 1

    def _client_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def buy(self, notional, cash, equity, held_value):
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

    def sell(self, qty):
        return {
            "side": "sell",
            "client_id": self._client_id(),
            "symbol": SYMBOL,
            "qty": str(qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


class Strategy:
    """Donchian breakout selektif; perilaku identik dengan versi builder."""

    def __init__(self, hello, config=CONFIG):
        self.config = config
        self.hello = hello
        self.start_cash = int(hello["capital"]["quote_units"])
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        symbol = self._find_symbol(hello["symbols"])
        self.price_scale = int(symbol["price_scale"])
        self.qty_scale = int(symbol["qty_scale"])
        self.window = PriceWindow()
        self.peak = None
        self.orders = OrderFactory(self.min_notional, self.max_weight_bps)
        # Tabel dispatch tier entry, sesuai urutan prioritas aslinya:
        # strong -> scout -> late. Tier pertama yang predikatnya benar
        # langsung memutuskan (return), tier berikutnya tidak dicoba.
        self.entry_tiers = [
            ("strong", self._strong_fires, self._full_size),
            ("scout", self._scout_fires, self._scout_size),
            ("late", self._late_fires, self._late_size),
        ]

    @staticmethod
    def _find_symbol(symbols):
        for entry in symbols:
            if entry["symbol"] == SYMBOL:
                return entry
        raise ValueError("symbol %s not in hello universe" % SYMBOL)

    # -- konversi harga / nilai (integer math, urutan operasi dipertahankan) --

    def entry_price(self, holding):
        qty = int(holding["qty"])
        cost = int(holding["cost_quote_units"])
        if qty <= 0:
            return None
        return cost * 10 ** (self.qty_scale + self.price_scale) // (
            qty * 10 ** self.quote_scale
        )

    def position_value(self, qty, close):
        return qty * close * 10 ** self.quote_scale // (
            10 ** (self.qty_scale + self.price_scale)
        )

    # -- sinyal --

    def compute_signals(self, close, n):
        cfg = self.config
        signals = Signals()
        if n > cfg.strong_lookback:
            signals.hi240 = self.window.high_before(cfg.strong_lookback)
            signals.strong = (
                close * cfg.strong_buf_den > signals.hi240 * cfg.strong_buf_num
            )
        if n > cfg.exit_lookback:
            signals.lo120 = self.window.low_before(cfg.exit_lookback)
            signals.hi120 = self.window.high_before(cfg.scout_lookback)
        return signals

    # -- predikat + ukuran tiap tier entry (dipakai tabel dispatch) --

    def _strong_fires(self, signals, n, ever_traded):
        return signals.strong

    def _scout_fires(self, signals, n, ever_traded):
        cfg = self.config
        return (
            not ever_traded
            and signals.hi120 is not None
            and n > cfg.scout_from
            and self._last_close * cfg.scout_buf_den
            > signals.hi120 * cfg.scout_buf_num
        )

    def _late_fires(self, signals, n, ever_traded):
        cfg = self.config
        return (
            not ever_traded
            and signals.hi120 is not None
            and n > cfg.late_from
            and self._last_close > signals.hi120
        )

    def _full_size(self, cash):
        return cash

    def _scout_size(self, cash):
        cfg = self.config
        return cash * cfg.scout_num // cfg.scout_den

    def _late_size(self, cash):
        cfg = self.config
        return cash * cfg.late_num // cfg.late_den

    # -- keputusan per batch --

    def on_batch(self, batch):
        bar = None
        for candidate in batch.get("bars", []):
            if candidate.get("symbol") == SYMBOL:
                bar = candidate
                break
        if bar is None:
            # Tanpa bar untuk simbol ini: tidak ada yang diputuskan.
            return []
        close = int(bar["c"])
        self._last_close = close
        self.window.append(bar)
        n = len(self.window)

        account = batch["account"]
        snap = PositionSnapshot.from_account(
            account, self.start_cash, self.entry_price, self.position_value
        )
        if snap.holding is None:
            self.peak = None
        else:
            snap.held_value = self.position_value(snap.held_qty, close)
            if self.peak is None:
                self.peak = snap.entry
            if close > self.peak:
                self.peak = close

        signals = self.compute_signals(close, n)
        if snap.holding is not None:
            return self._decide_holding(snap, signals, close)
        return self._decide_flat(snap, signals, n)

    def _decide_holding(self, snap, signals, close):
        cfg = self.config
        # Top-up posisi parsial (scout) saat sinyal strong muncul.
        if snap.held_value * 2 < snap.equity and signals.strong:
            order = self.orders.buy(
                snap.cash, snap.cash, snap.equity, snap.held_value
            )
            if order is not None:
                return [order]
            # Top-up gagal (di bawah min notional / tanpa room): jatuh ke
            # uji exit di bawah, seperti versi aslinya.
        if (
            (signals.lo120 is not None and close < signals.lo120)
            or (
                self.peak is not None
                and close * cfg.stop_den <= self.peak * cfg.trail_num
            )
            or (
                snap.entry is not None
                and close * cfg.stop_den <= snap.entry * cfg.hard_num
            )
        ):
            return [self.orders.sell(snap.held_qty)]
        return []

    def _decide_flat(self, snap, signals, n):
        for _name, fires, size_of in self.entry_tiers:
            if fires(signals, n, snap.ever_traded):
                order = self.orders.buy(
                    size_of(snap.cash), snap.cash, snap.equity, 0
                )
                if order is not None:
                    return [order]
                return []
        return []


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
            bot = Strategy(msg)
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
