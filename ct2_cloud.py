# -*- coding: utf-8 -*-
"""ct2_cloud.py – CT-2.0 GIẢ LẬP chạy trên GitHub Actions, dữ liệu OKX USDT-SWAP (chỉ API công khai, stdlib).

⛔ KHÔNG giao dịch thật, KHÔNG API key. Logic = bot_ct2.py (Engine chép nguyên, chỉ bỏ numpy/pandas):
  - Vào lệnh khi nến 4H ĐÓNG (Donchian/EMA200/BTC regime/ER/funding 24h), khớp giá last OKX × (1 ± slip).
  - Stop/trailing kiểm LIÊN TỤC theo nến 1m OKX (H/L, nến đã đóng xét đúng 1 lần bằng con trỏ m1_xong,
    nến 1m đang chạy chỉ kiểm chạm stop), mỗi ~20 s. Khớp stop = stop × (1 ∓ 0,3%); nếu giá MỞ nến 1m
    đã vượt stop (gap) → giá mở × (1 ∓ 0,3%). Trailing chỉ dời sau khi nến 4H đóng (như backtest).
  - Khởi động mỗi lượt: XÉT BÙ khoảng trống từ lần kiểm cuối bằng nến 1m (H/L) và mọi nến 4H đã đóng.
  - Funding OKX thật (funding-rate-history) cộng vào lệnh mở.
  - Chạy vòng lặp tới hạn (mặc định 5h45m) → lưu state, commit, thoát; commit định kỳ ~12 phút.
Lệnh:  python ct2_cloud.py [--phut 345] [--giay 20] [--git] [--thu-tele]
"""
import argparse
import csv
import json
import math
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

VERSION = "CT-2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
BAR = 4 * 3600 * 1000
M1 = 60_000
OKX = "https://www.okx.com"

CFG = dict(
    symbols=["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "SOLUSDT",
             "AVAXUSDT", "LINKUSDT", "LTCUSDT", "DOTUSDT", "TRXUSDT", "BCHUSDT", "ATOMUSDT",
             "ETCUSDT", "NEARUSDT", "FILUSDT"],
    regime="BTCUSDT",
    ema_trend=200, donchian=20, atr_len=20,
    stop_atr=3.0, trail_atr=6.0,
    risk_per_trade=0.01, max_open_risk=0.04, max_same_dir=3, max_leverage=3.0,
    fee_taker=0.0005, slip=0.0005, stop_extra=0.001,
    dd_halve=0.20, dd_kill=0.30,
    cooldown_bars=6, min_notional=5.0,
    er_len=20, er_min=0.45,
    fund_win=6, fund_max=0.0006,
    tight_R=0.0, tight_atr=2.0, be_R=0.0,
)
SLIP_SL = 0.003            # khớp stop ×(1∓0,3%) – theo yêu cầu người dùng (= chuẩn WF)
N_4H = 1000                # số nến 4H đã đóng để tính chỉ báo (EMA200 hội tụ, khớp toàn chuỗi)
TRE_VAO_MAX_MS = 90 * M1   # nến 4H đóng phát hiện trễ hơn 90' (máy chủ ngừng lâu) → bỏ vào lệnh nến đó, ghi log
COMMIT_MOI_MS = 12 * M1

STATE = os.path.join(HERE, "state_ct2.json")
TRADES = os.path.join(HERE, "trades_live_ct2.csv")
LOG = os.path.join(HERE, "log_ct2_cloud.txt")
TRADE_FIELDS = ["version", "sym", "side", "t_in", "px_in", "t_out", "px_out", "qty",
                "gross", "fees", "funding", "net", "R", "reason"]


def ms_to_str(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def inst(sym):
    return sym[:-4] + "-USDT-SWAP"


# ───────────────────────── API OKX (thay được trong self-test) ─────────────────────────
class OkxApi:
    def __init__(self):
        self.n_req = 0

    def _get(self, path, params, tries=5):
        url = OKX + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "paper-bot/1.0"})
        for i in range(tries):
            try:
                self.n_req += 1
                with urllib.request.urlopen(req, timeout=20) as r:
                    d = json.loads(r.read())
                if d.get("code") != "0":
                    raise RuntimeError(f"OKX code {d.get('code')} {d.get('msg')}")
                return d["data"]
            except Exception:
                if i == tries - 1:
                    raise
                time.sleep(1.5 * (i + 1))

    def _candles(self, sym, bar, tu_ms, limit_moi=100):
        """Nến từ tu_ms (giờ mở) tới nay, tăng dần, gồm nến đang chạy (cờ confirm). [t,o,h,l,c,confirm]"""
        rows = {}
        bms = {"1m": M1, "4H": BAR}[bar]
        lim = max(3, min(300, (int(time.time() * 1000) - tu_ms) // bms + 3))
        d = self._get("/api/v5/market/candles", {"instId": inst(sym), "bar": bar, "limit": lim})
        for r in d:
            rows[int(r[0])] = r
        after = min(rows) if rows else None
        while after is not None and after > tu_ms:
            d = self._get("/api/v5/market/history-candles", {"instId": inst(sym), "bar": bar, "after": after,
                                                             "limit": limit_moi})
            if not d:
                break
            for r in d:
                rows[int(r[0])] = r
            after = min(int(r[0]) for r in d)
            time.sleep(0.11)
        return [[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), r[8] == "1"]
                for k, r in sorted(rows.items()) if k >= tu_ms]

    def nen_1m(self, sym, tu_ms):
        return self._candles(sym, "1m", tu_ms)

    def nen_4h(self, sym, n):
        tu = (int(time.time() * 1000) // BAR - n - 2) * BAR
        return [b for b in self._candles(sym, "4H", tu) if b[5]][-n:]

    def gia(self):
        d = self._get("/api/v5/market/tickers", {"instType": "SWAP"})
        want = {inst(s): s for s in CFG["symbols"]}
        return {want[x["instId"]]: float(x["last"]) for x in d if x["instId"] in want}

    def funding(self, sym, limit=20):
        d = self._get("/api/v5/public/funding-rate-history", {"instId": inst(sym), "limit": limit})
        out = []
        for x in d:
            r = x.get("realizedRate") or x.get("fundingRate")
            out.append((int(x["fundingTime"]), float(r)))
        return sorted(out)


# ───────────────────────── chỉ báo (khớp bot_ct2.add_ind, không pandas) ─────────────────────────
def chi_bao(bars, c, fund):
    """bars: [[t,o,h,l,c,...]] tăng dần (đã đóng). fund: {giờ mở nến 4h: tổng rate}. → list dict mỗi nến."""
    n = len(bars)
    nan = float("nan")
    out = []
    a_ema = 2 / (c["ema_trend"] + 1)
    a_atr = 1 / c["atr_len"]
    ema = atr = None
    L, D = c["er_len"], c["donchian"]
    fr = [fund.get(b[0], 0.0) for b in bars]
    for i in range(n):
        t, o, h, l, cl = bars[i][:5]
        ema = cl if ema is None else a_ema * cl + (1 - a_ema) * ema
        if i == 0:
            tr = h - l
        else:
            pc = bars[i - 1][4]
            tr = max(h - l, abs(h - pc), abs(l - pc))
        atr = tr if atr is None else a_atr * tr + (1 - a_atr) * atr
        if i >= L:
            den = sum(abs(bars[j][4] - bars[j - 1][4]) for j in range(i - L + 1, i + 1))
            er = abs(cl - bars[i - L][4]) / den if den != 0 else nan
        else:
            er = nan
        fsum = sum(fr[max(0, i - c["fund_win"] + 1):i + 1])
        if i >= D:
            dhi = max(b[2] for b in bars[i - D:i])
            dlo = min(b[3] for b in bars[i - D:i])
            mom = (cl - bars[i - D][4]) / atr if atr else nan
        else:
            dhi = dlo = mom = nan
        out.append(dict(t=t, o=o, h=h, l=l, c=cl, er=er, fsum=fsum, ema=ema, atr=atr, dhi=dhi, dlo=dlo, mom=mom, n=i))
    return out


class Row(dict):
    __getattr__ = dict.get


# ───────────────────────── lõi (chép bot_ct2.Engine) ─────────────────────────
class Engine:
    def __init__(self, c, capital):
        self.c = c
        self.cash = float(capital)
        self.peak = float(capital)
        self.pos, self.cool = {}, {}
        self.killed, self.kill_t = False, None
        self.risk_mult = 1.0
        self.on_trade = None

    def equity(self, prices):
        return self.cash + sum(p["side"] * (prices.get(s, p["entry"]) - p["entry"]) * p["qty"] for s, p in self.pos.items())

    def open_risk(self):
        return sum(max(0.0, p["side"] * (p["entry"] - p["stop"])) * p["qty"] for p in self.pos.values())

    def notional(self):
        return sum(p["qty"] * p["entry"] for p in self.pos.values())

    def count_dir(self, side):
        return sum(1 for p in self.pos.values() if p["side"] == side)

    def update_dd(self, eq, t):
        self.peak = max(self.peak, eq)
        dd = 1 - eq / self.peak if self.peak > 0 else 0
        self.risk_mult = 0.5 if dd >= self.c["dd_halve"] else 1.0
        if dd >= self.c["dd_kill"] and not self.killed:
            self.killed, self.kill_t = True, t
        return dd

    def try_enter(self, sym, side, ref_px, atr, t, eq):
        c = self.c
        if sym in self.pos or self.killed or not (atr > 0) or not (eq > 0):
            return False
        fill = ref_px * (1 + side * c["slip"])
        dist = c["stop_atr"] * atr
        stop = fill - side * dist
        if stop <= 0:
            return False
        risk_usd = min(eq * c["risk_per_trade"] * self.risk_mult, eq * c["max_open_risk"] - self.open_risk())
        if risk_usd <= 0:
            return False
        qty = risk_usd / (dist + fill * (2 * c["fee_taker"] + c["slip"] + c["stop_extra"]))
        qty = min(qty, max(0.0, c["max_leverage"] * eq - self.notional()) / fill)
        if qty * fill < c["min_notional"]:
            return False
        fee = qty * fill * c["fee_taker"]
        self.cash -= fee
        self.pos[sym] = dict(side=side, entry=fill, qty=qty, stop=stop, best=fill, t_in=t, fee=fee, fund=0.0,
                             risk0=dist * qty, trailed=False, fund_from=t)
        return True

    def close_pos(self, sym, px, t, reason):
        p = self.pos.pop(sym)
        gross = p["side"] * (px - p["entry"]) * p["qty"]
        fee_out = p["qty"] * px * self.c["fee_taker"]
        self.cash += gross - fee_out
        net = gross - p["fee"] - fee_out + p["fund"]
        tr = dict(version=VERSION, sym=sym, side="LONG" if p["side"] > 0 else "SHORT",
                  t_in=ms_to_str(p["t_in"]), px_in=round(p["entry"], 8), t_out=ms_to_str(t), px_out=round(px, 8),
                  qty=round(p["qty"], 8), gross=round(gross, 4), fees=round(p["fee"] + fee_out, 4),
                  funding=round(p["fund"], 4), net=round(net, 4),
                  R=round(net / p["risk0"], 3) if p["risk0"] > 0 else 0.0, reason=reason)
        self.cool[sym] = t + self.c["cooldown_bars"] * BAR
        if self.on_trade:
            self.on_trade(tr)
        return tr

    def stop_fill(self, p, px_hit):
        return px_hit * (1 - SLIP_SL) if p["side"] > 0 else px_hit * (1 + SLIP_SL)

    def check_stop_bar(self, sym, o, h, l, t_exit):
        """Nến (1m) chạm stop? Giá mở đã vượt stop → khớp giá mở (gap). Trả trade hoặc None."""
        p = self.pos[sym]
        if p["side"] > 0 and l <= p["stop"]:
            px = self.stop_fill(p, min(o, p["stop"]))
        elif p["side"] < 0 and h >= p["stop"]:
            px = self.stop_fill(p, max(o, p["stop"]))
        else:
            return None
        return self.close_pos(sym, px, t_exit, "TRAIL" if p["trailed"] else "SL")

    def on_close(self, sym, row):
        p = self.pos[sym]
        if not (row.atr > 0):
            return
        c = self.c
        unit = p["risk0"] / p["qty"] if p["qty"] > 0 else 0
        gain_R = p["side"] * (row.c - p["entry"]) / unit if unit > 0 else 0
        k = c["tight_atr"] if c["tight_R"] and gain_R >= c["tight_R"] else c["trail_atr"]
        if c["be_R"] and gain_R >= c["be_R"]:
            be = p["entry"] * (1 + p["side"] * (2 * c["fee_taker"] + c["slip"]))
            if p["side"] * (be - p["stop"]) > 0:
                p["stop"], p["trailed"] = be, True
        if p["side"] > 0:
            p["best"] = max(p["best"], row.c)
            new = p["best"] - k * row.atr
            if new > p["stop"]:
                p["stop"], p["trailed"] = new, True
        else:
            p["best"] = min(p["best"], row.c)
            new = p["best"] + k * row.atr
            if new < p["stop"]:
                p["stop"], p["trailed"] = new, True

    def apply_funding(self, sym, rate, price):
        p = self.pos[sym]
        f = -p["side"] * p["qty"] * price * rate
        self.cash += f
        p["fund"] += f

    def signals(self, rows, btc, t):
        c = self.c
        if self.killed or btc is None or btc.n < c["ema_trend"]:
            return []
        bull, bear = btc.c > btc.ema, btc.c < btc.ema
        cand = []
        for sym, r in rows.items():
            if sym in self.pos or self.cool.get(sym, 0) > t or r.n < c["ema_trend"]:
                continue
            if any(v != v for v in (r.dhi, r.dlo, r.atr, r.mom)):
                continue
            if c["er_min"] and not (r.er >= c["er_min"]):
                continue
            fm = c["fund_max"]
            if bull and r.c > r.dhi and r.c > r.ema and (fm is None or r.fsum <= fm):
                cand.append((r.mom, sym, 1, r.atr))
            elif bear and r.c < r.dlo and r.c < r.ema and (fm is None or -r.fsum <= fm):
                cand.append((-r.mom, sym, -1, r.atr))
        cand.sort(reverse=True)
        out, cnt = [], {1: self.count_dir(1), -1: self.count_dir(-1)}
        for score, sym, side, atr in cand:
            if cnt[side] < c["max_same_dir"]:
                out.append((sym, side, atr))
                cnt[side] += 1
        return out


# ───────────────────────── bot chạy một lượt dài ─────────────────────────
class Bot:
    def __init__(self, api, clock=None, sleep=None, committer=None, notifier=None, thu_muc=HERE, c=None, bang=None):
        self.api = api
        self.bang = bang       # hàm (bot) → bảng theo dõi (chuỗi ```…```); None = không kèm bảng (test)
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.sleep = sleep or time.sleep
        self.committer = committer
        self.notifier = notifier
        self.c = dict(c or CFG)
        self.f_state = os.path.join(thu_muc, "state_ct2.json")
        self.f_trades = os.path.join(thu_muc, "trades_live_ct2.csv")
        self.f_log = os.path.join(thu_muc, "log_ct2_cloud.txt")
        self.eng = Engine(self.c, 500.0)
        self.eng.on_trade = self._ghi_trade
        self.st = {}
        self.cache4 = {}       # sym -> (closed_bar, rows by t)
        self.tin = []

    # ---- sổ sách ----
    def log(self, msg):
        line = f"[{ms_to_str(self.clock())}] {msg}"
        print(line, flush=True)
        with open(self.f_log, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def bao(self, msg):
        # 30/12/2026 Tuấn Anh: mỗi tin VÀO/ĐÓNG kèm BẢNG THEO DÕI tất cả bot (bang_theo_doi.py, đọc repo future qua raw)
        if self.bang:
            try:
                msg = msg + "\n" + self.bang(self)
            except Exception as e:
                msg = msg + f"\n(bảng theo dõi lỗi: {type(e).__name__})"
        self.tin.append(msg)
        if self.notifier:
            try:
                self.notifier(msg)
            except Exception as e:
                self.log(f"⚠ gửi Telegram lỗi: {type(e).__name__}")

    def _ghi_trade(self, tr):
        new = not os.path.exists(self.f_trades)
        with open(self.f_trades, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
            if new:
                w.writeheader()
            w.writerow(tr)
        self.log(f"ĐÓNG {tr['side']} {tr['sym']} {tr['reason']} @ {tr['px_out']:.6g} net {tr['net']:+.2f}$ R {tr['R']:+.2f}")
        self.bao(f"{'✅' if tr['net'] > 0 else '❌'} CT2 ĐÓNG {tr['side']} {tr['sym'][:-4]} {tr['reason']} @ {tr['px_out']:.6g}\n"
                 f"net {tr['net']:+.2f}$ (R {tr['R']:+.2f}) | vốn {self.eng.cash:.2f}$ | giả lập, dữ liệu OKX")
        self.luu()

    def nap(self):
        if os.path.exists(self.f_state):
            with open(self.f_state, encoding="utf-8") as f:
                self.st = json.load(f)
            e = self.eng
            e.cash, e.peak = self.st["cash"], self.st["peak"]
            e.pos, e.cool = self.st.get("pos", {}), self.st.get("cool", {})
            e.killed, e.kill_t = self.st.get("killed", False), self.st.get("kill_t")
        self.st.setdefault("last_bar", 0)

    def luu(self):
        e = self.eng
        self.st.update(version=VERSION, nguon="OKX USDT-SWAP (GitHub Actions)", cash=e.cash, peak=e.peak, pos=e.pos,
                       cool=e.cool, killed=e.killed, kill_t=e.kill_t)
        tmp = self.f_state + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.st, f, indent=1, ensure_ascii=False)
        os.replace(tmp, self.f_state)

    # ---- dữ liệu 4H ----
    def rows_4h(self, sym, closed):
        ca = self.cache4.get(sym)
        if ca and ca[0] == closed:
            return ca[1]
        bars = [b for b in self.api.nen_4h(sym, N_4H) if b[0] <= closed]
        fund = {}
        if self.c["fund_max"] is not None:
            for ft, r in self.api.funding(sym, 12):
                k = (ft // 3600000 * 3600000) // BAR * BAR
                fund[k] = fund.get(k, 0.0) + r
        rows = {x["t"]: Row(x) for x in chi_bao(bars, self.c, fund)}
        self.cache4[sym] = (closed, rows)
        return rows

    # ---- kiểm stop theo nến 1m (dùng cho cả vòng thường và xét bù) ----
    def xet_vi_the(self, sym, now, bu=False):
        """Xét 1m đã đóng sau con trỏ, chèn dời trailing ở mỗi mốc đóng nến 4H. True nếu đã đóng lệnh."""
        e = self.eng
        p = e.pos[sym]
        closed4 = now // BAR * BAR - BAR
        p.setdefault("bar_xet", int(p["t_in"]) // BAR * BAR - BAR)
        p.setdefault("m1_xong", int(p["t_in"]) // M1 * M1)
        tu = int(p["m1_xong"]) + M1
        bars = self.api.nen_1m(sym, tu)
        bars = [b for b in bars if b[0] >= tu]
        n_bu = 0
        for b in bars:
            t0, o, h, l, cl, ok = b
            # trước khi xét nến 1m thuộc nến 4H mới: dời trailing cho các nến 4H đã đóng trước nó
            while int(p["bar_xet"]) + BAR <= closed4 and t0 >= int(p["bar_xet"]) + 2 * BAR:
                T = int(p["bar_xet"]) + BAR
                rows = self.rows_4h(sym, closed4)
                if T in rows:
                    e.on_close(sym, rows[T])
                p["bar_xet"] = T
                if bu:
                    self.log(f"Xét bù {sym}: dời trailing theo nến 4H {ms_to_str(T)} → stop {p['stop']:.6g}")
            if not ok:                                   # nến 1m đang chạy: chỉ kiểm chạm stop
                tr = e.check_stop_bar(sym, o, h, l, now)
                return tr is not None
            tr = e.check_stop_bar(sym, o, h, l, t0 + M1)
            if tr is not None:
                if bu:
                    self.log(f"⚠ Xét bù: {sym} chạm stop trong nến 1m {ms_to_str(t0)} (khoảng trống giữa 2 lượt)")
                return True
            p["m1_xong"] = t0
            n_bu += 1
        # mọi 1m của nến 4H vừa đóng đã xét → dời trailing
        while int(p["bar_xet"]) + BAR <= closed4 and int(p["m1_xong"]) >= int(p["bar_xet"]) + 2 * BAR - M1:
            T = int(p["bar_xet"]) + BAR
            rows = self.rows_4h(sym, closed4)
            if T in rows:
                e.on_close(sym, rows[T])
            p["bar_xet"] = T
        if bu and n_bu:
            self.log(f"Xét bù {sym}: {n_bu} nến 1m từ {ms_to_str(tu)}, không chạm stop (stop {p['stop']:.6g})")
        return False

    # ---- một vòng ----
    def vong(self, bu=False):
        e = self.eng
        now = self.clock()
        px = self.api.gia()
        for s in list(e.pos):
            try:
                self.xet_vi_the(s, now, bu=bu)
            except Exception as ex:
                self.log(f"⚠ kiểm {s} lỗi: {ex}")
        closed = now // BAR * BAR - BAR
        if closed > self.st["last_bar"]:
            # chờ mọi lệnh mở đã dời trailing tới nến này (1m cuối có thể trễ vài giây)
            if any(int(p.get("bar_xet", 0)) < closed for p in e.pos.values()):
                return px
            rows = {}
            for s in self.c["symbols"]:
                try:
                    r = self.rows_4h(s, closed)
                    if closed in r:
                        rows[s] = r[closed]
                except Exception as ex:
                    self.log(f"⚠ tải 4H {s} lỗi: {ex}")
            if self.c["regime"] not in rows:
                self.log("⚠ chưa có nến 4H BTC đã đóng – thử lại vòng sau")
                return px
            for s in list(e.pos):
                self.ap_funding(s, px.get(s, e.pos[s]["entry"]), now)
            eq = e.equity(px)
            dd = e.update_dd(eq, now)
            if e.killed and e.pos:
                self.log("⛔ KILL SWITCH — đóng toàn bộ, dừng vào lệnh mới.")
                for s in list(e.pos):
                    e.close_pos(s, e.stop_fill(e.pos[s], px.get(s, e.pos[s]["entry"])), now, "KILL")
            tre = now - (closed + BAR)
            if tre > TRE_VAO_MAX_MS:
                self.log(f"⚠ nến {ms_to_str(closed)} phát hiện trễ {tre / 60000:.0f}' > {TRE_VAO_MAX_MS // 60000}' → bỏ vào lệnh nến này")
            else:
                for s, side, atr in e.signals(rows, rows.get(self.c["regime"]), closed):
                    if s in px and e.try_enter(s, side, px[s], atr, now, e.equity(px)):
                        p = e.pos[s]
                        p["bar_xet"] = closed
                        p["m1_xong"] = now // M1 * M1 - M1
                        p["nen_tin_hieu"] = closed
                        self.log(f"VÀO {'LONG' if side > 0 else 'SHORT'} {s} @ {p['entry']:.6g} SL {p['stop']:.6g} "
                                 f"qty {p['qty']:.6g} rủi ro {p['risk0']:.2f}$ (nến {ms_to_str(closed)}, trễ {tre / 1000:.0f}s)")
                        self.bao(f"🟢 CT2 VÀO {'LONG' if side > 0 else 'SHORT'} {s[:-4]} @ {p['entry']:.6g}\n"
                                 f"SL {p['stop']:.6g} | rủi ro {p['risk0']:.2f}$ | vốn {e.cash:.2f}$ | giả lập, dữ liệu OKX")
                        self.luu()
            self.log(f"Nến {ms_to_str(closed)} xong | vốn {e.equity(px):,.2f}$ | sụt {dd:.1%} | lệnh mở {len(e.pos)} | "
                     f"rủi ro mở {e.open_risk():.2f}$")
            self.st["last_bar"] = closed
        self.st["t_kiem"] = now
        return px

    def ap_funding(self, s, price, now):
        p = self.eng.pos[s]
        try:
            for ft, r in self.api.funding(s, 20):
                if int(p["fund_from"]) < ft <= now:
                    self.eng.apply_funding(s, r, price)
                    p["fund_from"] = ft
        except Exception as ex:
            self.log(f"⚠ funding {s} lỗi: {ex}")

    # ---- cả lượt ----
    def chay(self, phut=345, giay=20):
        self.nap()
        t0 = self.clock()
        han = t0 + int(phut * M1)
        prev = self.st.get("t_kiem")
        ho = (t0 - prev) / 1000 if prev else None
        self.log(f"Khởi động lượt {VERSION} OKX — vốn {self.eng.cash:,.2f}$, {len(self.eng.pos)} lệnh mở, "
                 f"hở với lần kiểm cuối {('%.0fs' % ho) if ho is not None else 'n/a'}, hạn {ms_to_str(han)}")
        lt = {"bat_dau": t0, "ho_truoc_s": ho, "vong": 0, "khoang_tb_s": None, "khoang_max_s": None}
        self.vong(bu=True)
        self.luu()
        lan_commit = self.clock()
        if self.committer:
            self.committer("CT2: khởi động lượt")
        last = self.clock()
        tong, mx, n = 0.0, 0.0, 0
        while True:
            now = self.clock()
            if now + giay * 1000 >= han:
                break
            self.sleep(max(0.0, giay - (now - last) / 1000))
            try:
                self.vong()
            except Exception as ex:
                self.log(f"⚠ lỗi vòng: {ex}")
            now = self.clock()
            k = (now - last) / 1000
            tong, mx, n = tong + k, max(mx, k), n + 1
            last = now
            if now - lan_commit >= COMMIT_MOI_MS:
                lt.update(vong=n, khoang_tb_s=round(tong / n, 1), khoang_max_s=round(mx, 1))
                self.st["luot"] = lt
                self.luu()
                if self.committer:
                    self.committer("CT2: lưu định kỳ")
                lan_commit = now
        lt.update(vong=n, khoang_tb_s=round(tong / n, 1) if n else None, khoang_max_s=round(mx, 1) if n else None,
                  ket_thuc=self.clock())
        self.st["luot"] = lt
        hist = self.st.setdefault("lich_su_luot", [])
        hist.append({k: lt[k] for k in ("bat_dau", "ho_truoc_s", "vong", "khoang_tb_s", "khoang_max_s", "ket_thuc")})
        del hist[:-50]
        self.log(f"Kết thúc lượt: {n} vòng, khoảng kiểm TB {lt['khoang_tb_s']}s, max {lt['khoang_max_s']}s, "
                 f"vốn {self.eng.cash:,.2f}$, lệnh mở {len(self.eng.pos)}")
        self.luu()
        if self.committer:
            self.committer("CT2: kết thúc lượt")


# ───────────────────────── git + Telegram (chỉ khi chạy thật) ─────────────────────────
def git_commit(msg):
    def g(*a):
        return subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True)
    g("add", "state_ct2.json", "trades_live_ct2.csv", "log_ct2_cloud.txt")
    if g("diff", "--cached", "--quiet").returncode == 0:
        return
    g("commit", "-m", msg)
    for i in range(4):
        g("pull", "--rebase", "-q")
        r = g("push", "-q")
        if r.returncode == 0:
            return
        time.sleep(3 * (i + 1))
    print("⚠ push lỗi:", r.stderr[-300:], flush=True)


def bang_theo_doi(bot):
    """30/12/2026: bảng theo dõi tất cả bot – CT2 từ bộ nhớ lượt này (đúng sau vào/đóng), future đọc raw GitHub."""
    import bang_theo_doi as BT
    e = bot.eng
    st2 = {"cash": e.cash, "peak": e.peak, "pos": e.pos, "killed": e.killed, "reset_von": bot.st.get("reset_von")}
    tr2 = []
    if os.path.exists(bot.f_trades):
        with open(bot.f_trades, encoding="utf-8", newline="") as f:
            tr2 = list(csv.DictReader(f))
    fut = BT.doc_future_raw()
    gia = BT.gia_okx()
    bot_chay = True
    if fut:
        t = fut["state"].get("t_vong_cuoi_ms")
        bot_chay = bool(t) and (time.time() * 1000 - t) <= 10 * M1
    return BT.dung_bang(fut, (st2, tr2), gia, bot_chay=bot_chay)


def telegram(msg):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        return False
    import html                       # 30/12/2026: ``` → <pre> (bảng theo dõi) như bot future
    parts = msg.split("```")
    body = "\n".join(x for x in ((f"<pre>{html.escape(p.strip(chr(10)))}</pre>" if i % 2 else html.escape(p.strip(chr(10))))
                                 for i, p in enumerate(parts)) if x)
    data = urllib.parse.urlencode({"chat_id": chat, "text": body[:4096], "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data), timeout=20).read()
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phut", type=float, default=345)
    ap.add_argument("--giay", type=float, default=20)
    ap.add_argument("--git", action="store_true")
    ap.add_argument("--thu-tele", action="store_true")
    a = ap.parse_args()
    if a.thu_tele:
        ok = telegram("CT2 đã chuyển lên GitHub – tin thử")
        print("đã gửi tin thử" if ok else "⚠ thiếu secret TELEGRAM_* – không gửi")
        return
    bot = Bot(OkxApi(), committer=git_commit if a.git else None, notifier=telegram, bang=bang_theo_doi)
    bot.chay(a.phut, a.giay)


if __name__ == "__main__":
    main()
