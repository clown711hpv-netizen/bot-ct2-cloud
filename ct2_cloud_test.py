# -*- coding: utf-8 -*-
"""ct2_cloud_test.py – self-test ct2_cloud.py bằng API giả + đồng hồ giả (không mạng). In ĐẠT/TRƯỢT từng mục.
python -X utf8 -B ct2_cloud_test.py
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ct2_cloud as C   # noqa: E402

BAR, M1 = C.BAR, C.M1
T0 = 1_790_000_000_000 // BAR * BAR          # mốc gốc
KQ = []


def kiem(ten, dk, chi_tiet=""):
    KQ.append((ten, bool(dk)))
    print(("ĐẠT   " if dk else "TRƯỢT ") + ten + (f"  [{chi_tiet}]" if chi_tiet else ""))


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += int(s * 1000) + 300        # mỗi vòng tốn thêm 0,3 s


class FakeApi:
    """BTC, ETH tăng đều (xu hướng sạch → tín hiệu LONG); coin khác đi ngang (ER NaN → không tín hiệu)."""
    def __init__(self, clock):
        self.clock = clock
        self.de = {}          # (sym, t_1m) -> (o,h,l,c) ghi đè
        self.goi_1m = 0

    def gia_tai(self, sym, t):
        if sym in ("BTCUSDT", "ETHUSDT"):
            return 100.0 + (t - T0) / BAR * 1.0 + (900 if sym == "BTCUSDT" else 0)
        return 50.0

    def nen_4h(self, sym, n):
        closed = self.clock() // BAR * BAR - BAR
        out = []
        for i in range(n):
            T = closed - (n - 1 - i) * BAR
            o, c = self.gia_tai(sym, T), self.gia_tai(sym, T + BAR)
            out.append([T, o, max(o, c) + 0.2, min(o, c) - 0.2, c, True])
        return out

    def nen_1m(self, sym, tu):
        self.goi_1m += 1
        now = self.clock()
        out = []
        t = tu
        while t <= now // M1 * M1:
            if (sym, t) in self.de:
                o, h, l, c = self.de[(sym, t)]
            else:
                o, c = self.gia_tai(sym, t), self.gia_tai(sym, t + M1)
                h, l = max(o, c) + 0.001, min(o, c) - 0.001
            out.append([t, o, h, l, c, t + M1 <= now])
            t += M1
        return out

    def gia(self):
        return {s: self.gia_tai(s, self.clock()) for s in C.CFG["symbols"]}

    def funding(self, sym, limit=20):
        return []


def moi(tmp, clock, api=None, committer=None):
    api = api or FakeApi(clock)
    b = C.Bot(api, clock=clock, sleep=clock.sleep, committer=committer, thu_muc=tmp)
    return b, api


def tao_state(tmp):
    json.dump({"version": "CT-2.0", "cash": 490.0, "peak": 510.0, "pos": {}, "cool": {}, "killed": False,
               "kill_t": None, "last_bar": 0}, open(os.path.join(tmp, "state_ct2.json"), "w"))


def main():
    tmp = tempfile.mkdtemp(prefix="ct2cloud_")
    try:
        tao_state(tmp)
        # 1) vào lệnh khi nến 4H đóng + không vào trùng
        ck = Clock(T0 + 300 * BAR + 30_000)
        b, api = moi(tmp, ck)
        b.nap()
        b.vong(bu=True)
        b.luu()
        kiem("vào LONG BTC + ETH khi nến 4H đóng", set(b.eng.pos) == {"BTCUSDT", "ETHUSDT"}
             and all(p["side"] == 1 for p in b.eng.pos.values()), str(list(b.eng.pos)))
        kiem("last_bar = nến vừa đóng", b.st["last_bar"] == ck() // BAR * BAR - BAR)
        n_vao = sum(1 for ln in open(os.path.join(tmp, "log_ct2_cloud.txt"), encoding="utf-8") if " VÀO " in ln)
        for _ in range(3):
            ck.t += 20_000
            b.vong()
        n_vao2 = sum(1 for ln in open(os.path.join(tmp, "log_ct2_cloud.txt"), encoding="utf-8") if " VÀO " in ln)
        kiem("không vào trùng khi quét lại cùng nến 4H", n_vao == 2 and n_vao2 == 2 and len(b.eng.pos) == 2)
        b.luu()

        # 2) xét bù nhiều nến 4H (bot mới, đồng hồ nhảy 6 nến) + trailing
        stop0 = b.eng.pos["BTCUSDT"]["stop"]
        p0 = json.loads(json.dumps(b.eng.pos["BTCUSDT"]))
        ck2 = Clock(ck.t + 6 * BAR)
        b2, api2 = moi(tmp, ck2)
        b2.nap()
        b2.vong(bu=True)
        p = b2.eng.pos.get("BTCUSDT")
        closed = ck2() // BAR * BAR - BAR
        # kỳ vọng: áp on_close lần lượt cho từng nến 4H từ bar_xet+BAR tới closed
        e = C.Engine(C.CFG, 500)
        e.pos["BTCUSDT"] = p0
        rows = b2.rows_4h("BTCUSDT", closed)
        T = p0["bar_xet"] + BAR
        k = 0
        while T <= closed:
            e.on_close("BTCUSDT", rows[T])
            T += BAR
            k += 1
        kiem("xét bù nhiều nến 4H: bar_xet tới nến đóng mới nhất", p is not None and p["bar_xet"] == closed, f"{k} nến")
        kiem("trailing dời đúng như on_close tuần tự", p is not None and abs(p["stop"] - e.pos["BTCUSDT"]["stop"]) < 1e-9
             and p["stop"] > stop0 and p["trailed"], f"{stop0:.4f} → {p['stop']:.4f}" if p else "")
        kiem("xét bù ghi log", any("Xét bù" in ln for ln in open(os.path.join(tmp, "log_ct2_cloud.txt"), encoding="utf-8")))
        b2.luu()

        # 3) thứ tự quanh mốc 4H: 1m trước mốc chạm vùng giữa stop cũ/mới → KHÔNG đóng; sau mốc → đóng
        pE = b2.eng.pos["ETHUSDT"]
        stop_cu = pE["stop"]
        Tn = ck2() // BAR * BAR          # nến 4H đang chạy, đóng tại Tn+BAR
        ck3 = Clock(Tn + BAR + 90_000)   # 1m sau mốc đã đóng
        b3, api3 = moi(tmp, ck3)
        b3.nap()
        rows = b3.rows_4h("ETHUSDT", Tn)
        e = C.Engine(C.CFG, 500)
        e.pos["ETHUSDT"] = json.loads(json.dumps(pE))
        e.on_close("ETHUSDT", rows[Tn])
        stop_moi = e.pos["ETHUSDT"]["stop"]
        giua = (stop_cu + stop_moi) / 2
        hi = api3.gia_tai("ETHUSDT", Tn + BAR - M1)
        api3.de[("ETHUSDT", Tn + BAR - M1)] = (hi, hi, giua, hi)            # trước mốc: chạm vùng giữa
        api3.de[("ETHUSDT", Tn + BAR)] = (hi, hi, giua, hi)                 # sau mốc: chạm vùng giữa
        b3.vong()
        tr = [ln for ln in open(os.path.join(tmp, "trades_live_ct2.csv"), encoding="utf-8")][1:] if os.path.exists(
            os.path.join(tmp, "trades_live_ct2.csv")) else []
        ok = "ETHUSDT" not in b3.eng.pos and len(tr) == 1 and abs(float(tr[0].split(",")[6]) - stop_moi * (1 - C.SLIP_SL)) < 1e-9
        kiem("1m trước mốc 4H dùng stop cũ, sau mốc dùng stop mới (đóng tại stop_mới×0,997)", ok,
             f"stop cũ {stop_cu:.4f} mới {stop_moi:.4f} tr {tr}")
        kiem("ghi giờ ra = cuối nến 1m chạm", len(tr) == 1 and tr[0].split(",")[5] == C.ms_to_str(Tn + BAR + M1))
        b3.luu()

        # 4) stop gap: giá mở 1m đã dưới stop → khớp giá mở ×0,997
        pB = b3.eng.pos["BTCUSDT"]
        tg = ck3() // M1 * M1 + M1
        ck3.t = tg + 2 * M1 + 5000
        o = pB["stop"] * 0.98
        api3.de[("BTCUSDT", tg)] = (o, o * 1.001, o * 0.999, o)
        st_truoc = pB["stop"]
        b3.vong()
        tr = open(os.path.join(tmp, "trades_live_ct2.csv"), encoding="utf-8").read().strip().splitlines()[-1].split(",")
        kiem("stop gap → giá mở × (1−0,3%)", "BTCUSDT" not in b3.eng.pos and abs(float(tr[6]) - o * (1 - C.SLIP_SL)) < 1e-9,
             f"stop {st_truoc:.4f} mở {o:.4f} khớp {tr[6]}")
        kiem("lý do TRAIL khi stop đã dời", tr[-1] == "TRAIL")
        b3.luu()

        # 5) chạy 2 lượt liên tiếp idempotent (không dữ liệu mới, cùng giờ)
        s1 = json.load(open(os.path.join(tmp, "state_ct2.json"), encoding="utf-8"))
        ntr1 = len(open(os.path.join(tmp, "trades_live_ct2.csv"), encoding="utf-8").readlines())
        for _ in range(2):
            bx, _ = moi(tmp, Clock(ck3.t))
            bx.nap()
            bx.vong(bu=True)
            bx.luu()
        s2 = json.load(open(os.path.join(tmp, "state_ct2.json"), encoding="utf-8"))
        ntr2 = len(open(os.path.join(tmp, "trades_live_ct2.csv"), encoding="utf-8").readlines())
        bo = lambda s: {k: v for k, v in s.items() if k not in ("t_kiem", "luot")}
        kiem("2 lượt liên tiếp idempotent (state + trades không đổi)", bo(s1) == bo(s2) and ntr1 == ntr2,
             f"pos {list(s2['pos'])} trades {ntr2 - 1}")

        # 6) thoát đúng hạn + commit định kỳ + đo khoảng kiểm
        tmp2 = tempfile.mkdtemp(prefix="ct2cloud2_")
        tao_state(tmp2)
        ck6 = Clock(T0 + 300 * BAR + 30_000)
        cm = []
        b6, _ = moi(tmp2, ck6, committer=lambda m: cm.append((ck6.t, m)))
        b6.chay(phut=40, giay=20)
        han = T0 + 300 * BAR + 30_000 + 40 * M1
        kiem("thoát đúng hạn (trước hạn, sát hạn ≤ 1 vòng)", han - 40_000 <= ck6.t < han, f"còn {(han - ck6.t) / 1000:.0f}s")
        dinh_ky = [t for t, m in cm if "định kỳ" in m]
        kiem("commit: khởi động + định kỳ ~12' + kết thúc", cm[0][1].endswith("khởi động lượt") and cm[-1][1].endswith("kết thúc lượt")
             and len(dinh_ky) == 3 and all(11.5 * M1 <= b - a <= 13 * M1 for a, b in zip([cm[0][0]] + dinh_ky, dinh_ky)),
             f"{len(cm)} commit, định kỳ {len(dinh_ky)}")
        lt = b6.st["luot"]
        kiem("đo khoảng kiểm TB ≈ 20 s", lt["khoang_tb_s"] is not None and 19.5 <= lt["khoang_tb_s"] <= 21, str(lt))

        # 7) xét bù khoảng trống giữa 2 lượt: 1m trong khoảng trống chạm stop → đóng ở giờ đó
        s = json.load(open(os.path.join(tmp2, "state_ct2.json"), encoding="utf-8"))
        kiem("lượt 1 có lệnh mở để thử khoảng trống", len(s["pos"]) == 2)
        t_cuoi = s["t_kiem"]
        ck7 = Clock(t_cuoi + 25 * M1)                    # hở 25 phút
        b7, api7 = moi(tmp2, ck7)
        b7.nap()
        pB = b7.eng.pos["BTCUSDT"]
        tz = (t_cuoi + 10 * M1) // M1 * M1
        g = api7.gia_tai("BTCUSDT", tz)
        api7.de[("BTCUSDT", tz)] = (g, g, pB["stop"] - 0.5, g)
        b7.chay(phut=1.5, giay=20)
        tr = open(os.path.join(tmp2, "trades_live_ct2.csv"), encoding="utf-8").read().strip().splitlines()[-1].split(",")
        kiem("xét bù khoảng trống: chạm stop trong 1m giữa 2 lượt → đóng tại stop×0,997, giờ ra trong khoảng trống",
             "BTCUSDT" not in b7.eng.pos and tr[1] == "BTCUSDT" and tr[5] == C.ms_to_str(tz + M1)
             and abs(float(tr[6]) - pB["stop"] * (1 - C.SLIP_SL)) < 1e-6, ",".join(tr[1:7]) + f" kỳ vọng {pB['stop'] * (1 - C.SLIP_SL)}")
        kiem("ETH không chạm → vẫn mở, con trỏ 1m nối tiếp", "ETHUSDT" in b7.eng.pos
             and b7.eng.pos["ETHUSDT"]["m1_xong"] >= ck7.t // M1 * M1 - 2 * M1)
        kiem("ghi hở với lần kiểm cuối ≈ 1500 s", abs((b7.st["luot"]["ho_truoc_s"] or 0) - 1500) < 1, str(b7.st["luot"]["ho_truoc_s"]))
        shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    d = sum(1 for _, x in KQ if x)
    print(f"\nTỔNG: {d}/{len(KQ)} ĐẠT, {len(KQ) - d} TRƯỢT")
    sys.exit(0 if d == len(KQ) else 1)


if __name__ == "__main__":
    main()
