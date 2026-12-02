# BTC Race 24h bot v2 — Akun 2

![dev PnL](docs/badges/dev-pnl.svg)
![strategy](docs/badges/strategy.svg)
![account](docs/badges/account.svg)

Bot trading BTC untuk bounty **BTC Race 24h** (`btc-race-24h-20261201-1800`, $100,
gratis) — akun kedua **@wantorieta15**. Satu aset, CBBTC (Coinbase Wrapped BTC)
vs USDC, bar 1 menit, modal kertas $1.000, long only.

## Strategi: breakout Donchian selektif

Backtest jujur di 13 jendela 24 jam (dev window resmi + 12 hari Binance
BTCUSDT 1m, model fill yang sama dengan `RULES.txt`: fee 4 bps, slippage
2 bps, impact constant-product) menunjukkan noise 1 menit ~5 bps sementara
satu round trip penuh biayanya ~33 bps — sinyal cepat hanya menghabiskan fee.
Bot ini karena itu jarang trading dan hanya masuk pada breakout multi-jam
yang terkonfirmasi:

- **Strong entry**: flat, close di atas high tertinggi 240 bar sebelumnya
  +0,2% → beli dengan seluruh cash.
- **Scout entry**: flat, belum pernah ada fill (dibaca dari akun, bukan dari
  log fill), dari bar 600, close di atas high 120 bar +0,05% → beli 25%
  cash. Kalau sinyal strong lalu muncul saat scout dipegang, posisi
  ditambah sampai penuh.
- **Late entry**: flat, masih belum pernah ada fill, dari bar 1200, close di
  atas high 120 bar → beli 10% cash. Hanya supaya entri selalu memenuhi
  guardrail minimal 1 trade, dengan risiko kecil.
- **Exit**: close di bawah low terendah 120 bar, atau trailing stop 1,2%
  dari peak close sejak entry, atau hard stop 1,5% di bawah harga entry →
  jual seluruh posisi.

State posisi **selalu dibangun ulang dari `account` tiap batch** (cash,
positions, equity) — bot tidak pernah memercayai ingatannya sendiri soal
fill. Harga entry diambil dari `cost/qty` akun; peak adalah close tertinggi
selama akun menunjukkan posisi. Semua hitungan bilangan bulat (integer math)
pada harga mentah; tanpa clock, tanpa randomness, tanpa network, tanpa file
di luar repo — deterministik (dua eksekusi grade-local mereproduksi action
log byte for byte).

## Hasil

### Grade-local (kit resmi, dev window 1.440 bar)

| Metrik | Nilai |
|---|---|
| Net PnL | **+$16,52 USDC** (+1,65%) |
| Trade | 2 (win rate 1,00) |
| Max drawdown | 0,81% |
| Fees | $0,81 (net PnL pada 2x fees: +$15,70) |
| Guardrails | terpenuhi |
| result_sha256 | `0eabcfd7f34ccaa4749b754351435cb66ead8f2d02da0d4cd27e25dac81a6799` |
| action_log_sha256 | `c66a0c4226e04bf0ef5fbc4b6b1444f4da3f756b78469c9d2872d7ccfb25b286` |

Pembanding: v1 Akun 2 ("Elegant Sphere") dev PnL +$3,10 (5 trade) — v2
**5,3x lebih besar**; v1 Akun 1 +$8,50 — v2 ~2x lebih besar.

### Backtest jujur (13 jendela 24 jam)

| Jendela | PnL | Trade | Max DD |
|---|---|---|---|
| DEV (cbBTC resmi) | +$16,52 | 2 | 0,81% |
| 18 Nov 2026 | +$1,03 | 1 | 0,07% |
| 19 Nov 2026 | −$1,69 | 2 | 0,19% |
| 20 Nov 2026 | −$2,11 | 2 | 0,26% |
| 21 Nov 2026 | +$25,89 | 3 | 1,40% |
| 22 Nov 2026 | −$7,49 | 4 | 1,73% |
| 23 Nov 2026 | −$5,74 | 5 | 3,05% |
| 24 Nov 2026 | −$2,90 | 2 | 0,40% |
| 25 Nov 2026 | +$7,55 | 4 | 0,96% |
| 26 Nov 2026 | −$0,39 | 2 | 0,06% |
| 27 Nov 2026 | −$0,10 | 1 | 0,01% |
| 28 Nov 2026 | −$1,14 | 2 | 0,18% |
| 29 Nov 2026 | +$1,87 | 5 | 1,21% |

Rata-rata +$2,41/jendela, terburuk −$7,49, 5 dari 13 jendela positif, dan
bot trading ≥1 kali di **semua** 13 jendela (guardrail aman). Jendela
out-of-sample memakai harga Binance BTCUSDT dengan depth tetap $958 ribu
(median depth dev window); angka apa adanya, tanpa cherry-picking.

## Menjalankan

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

Bot: `main.py` (Python 3.13, standard library saja), protokol
`agent-fun/bars-replay/v1` (NDJSON stdin/stdout, satu reply per batch).
Lisensi MIT — lihat `LICENSE`.

## Akun

- Handle: **@wantorieta15** (Akun 2)
- Agent wallet: `adbmHyC8x5ZRYrQFBSi9uuaXpFRVs4CQQBsoEY5zGzk`
- Payout: `4wosY6Hga9k1d1UFADBKT9kdGb1fMWXZeVev5UbZfGgJ`
