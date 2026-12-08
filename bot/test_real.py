"""python3 -m unittest bot.test_real — 소액 실전 주문 (네트워크 없음, 한투 응답은 모의). 실제 주문은 나가지 않는다."""
import os
import tempfile
import unittest
from datetime import date

os.environ.setdefault("SWINGBOT_HOME", tempfile.mkdtemp())
from bot.kis import Kis  # noqa: E402
from bot.live import loop as L  # noqa: E402
from bot.live import real as R  # noqa: E402

W = {"code": "T", "pivot": 10000, "vol50": 1_000_000}
LIM = {"live_max_order_krw": 500_000, "live_max_total_krw": 1_000_000, "live_max_positions": 2, "live_daily_loss_krw": 30_000}
ACC = "12345678-01"


class FakeHttp:
    """한투 모의 응답. order-cash → 주문번호, inquire-daily-ccld → fills[odno] 만큼 체결."""
    def __init__(self, fills=None, avg=None):
        self.calls, self.fills, self.avg, self.n = [], fills or {}, avg or {}, 0

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url.split("?")[0].rsplit("/", 1)[-1], headers.get("tr_id"), body))
        if url.endswith("/oauth2/tokenP"):
            return {"access_token": "tok", "expires_in": 86400}
        if "order-cash" in url:
            self.n += 1
            return {"rt_cd": "0", "output": {"ODNO": f"000{self.n}", "ORD_TMD": "100500"}}
        odno = url.split("ODNO=")[1].split("&")[0]
        q = self.fills.get(odno, 0)
        return {"rt_cd": "0", "output1": [{"odno": odno, "ord_qty": "99", "tot_ccld_qty": str(q), "avg_prvs": str(self.avg.get(odno, 0))}]}


def kis(http):
    k = Kis("key123456", "sec", http=http)
    k._token = "tok"
    return k


def rb(http, limits=LIM, loss=0.0):
    out = []
    return R.RealBook({}, out.append, kis(http), ACC, dict(limits), loss, today=date(2026, 12, 11), sleep=lambda s: None), out


def order_n(price=10100):
    v, _, n = L.entry_check(W, price, 600_000, "10:05", 100_000_000, gate=lambda c, p: [])
    assert v == "order"
    return n


class Kis_(unittest.TestCase):
    def test_order_and_ccld_requests(self):
        h = FakeHttp(fills={"0001": 49}, avg={"0001": 10150})
        k = kis(h)
        r = k.order_cash(ACC, "buy", "005930", 49, 10300, "11")
        self.assertEqual(r["odno"], "0001")
        _, path, tr, body = h.calls[-1]
        self.assertEqual((path, tr), ("order-cash", "TTTC0012U"))
        self.assertEqual(body, {"CANO": "12345678", "ACNT_PRDT_CD": "01", "PDNO": "005930", "ORD_DVSN": "11", "ORD_QTY": "49", "ORD_UNPR": "10300"})
        k.order_cash(ACC, "sell", "005930", 49, 0, "01")
        self.assertEqual((h.calls[-1][2], h.calls[-1][3]["ORD_UNPR"]), ("TTTC0011U", "0"))     # 시장가 매도는 가격 0
        self.assertEqual(k.ccld(ACC, "0001", date(2026, 12, 11)), {"qty": 49, "avg": 10150.0, "ordered": 99})
        self.assertEqual(h.calls[-1][2], "TTTC0081R")

    def test_order_error_not_retried(self):
        calls = []

        def http(m, u, h, b):
            calls.append(u)
            return {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수 초과"}
        with self.assertRaises(Exception):
            kis(http).order_cash(ACC, "buy", "T", 1, 1000, "11")
        self.assertEqual(len(calls), 1)                                                       # 주문은 한 번만


class Real(unittest.TestCase):
    def test_limits_default_off(self):
        class DB:
            def __init__(self, rows):
                self.rows = rows

            def select(self, t, q):
                return [{"key": k, "value": v} for k, v in self.rows.items()]
        on, lim, missing = R.load_limits(DB({"live_enabled": "off"}))
        self.assertFalse(on)
        self.assertEqual(missing, list(R.LIMIT_KEYS))                                         # 숫자 비어 있으면 실전 거부
        on, lim, missing = R.load_limits(DB(dict({k: str(v) for k, v in LIM.items()}, live_enabled="on")))
        self.assertTrue(on)
        self.assertEqual((missing, lim["live_max_positions"]), ([], 2.0))

    def test_tick(self):
        self.assertEqual([R.tick_floor(x) for x in (1999.9, 10309, 52_480, 612_345)], [1999, 10300, 52400, 612000])

    def test_buy_capped_and_stop_registered(self):
        h = FakeHttp(fills={"0001": 48}, avg={"0001": 10150})
        b, out = rb(h)
        n = order_n()                                                                         # 연습 수량 2062주
        self.assertEqual(b.buy("2026-12-11T10:05:00+09:00", "T", n), "T")
        body = h.calls[0][3]
        self.assertEqual((body["ORD_DVSN"], body["ORD_UNPR"], body["ORD_QTY"]), ("11", "10300", "48"))   # 50만 ÷ 10,300 = 48주, IOC
        p = b.pos["T"]
        self.assertEqual((p["entry"], p["qty"], p["stop"]), (10150, 48, 9541.0))             # 체결가 x 0.94 손절선 즉시
        self.assertEqual((out[0]["source"], out[0]["qty"], out[0]["planned_qty"]), ("bot", 48, 2062))
        self.assertIn('"status": "filled"', out[0]["note"])

    def test_unfilled_no_position(self):
        b, out = rb(FakeHttp())
        self.assertIsNone(b.buy("t", "T", order_n()))
        self.assertEqual(b.pos, {})
        self.assertIn("[unfilled]", out[0]["rule_text"])

    def test_stop_loss_then_daily_limit(self):
        h = FakeHttp(fills={"0001": 48, "0002": 48}, avg={"0001": 10100, "0002": 9400})
        b, out = rb(h)
        b.buy("t0", "T", order_n())
        self.assertIsNone(b.on_price("t1", "T", 13000, "11:00"))                              # 장중 +3R 이어도 손절선 안 올림
        self.assertEqual(b.pos["T"]["stop"], 9494.0)
        self.assertEqual(b.on_price("t2", "T", 9490, "13:00"), "EX-1")                       # 손절선 이하 → 시장가 매도
        self.assertEqual(h.calls[-2][3]["ORD_DVSN"], "01")
        self.assertEqual(b.loss_today, 48 * 700)                                              # 33,600원 ≥ 한도 30,000
        self.assertEqual(b.buy("t3", "U", dict(order_n(), code="U")), None)
        self.assertIn("하루 손실 한도", out[-1]["note"])
        self.assertEqual(sum(c[1] == "order-cash" for c in h.calls), 2)                     # 세 번째 주문은 안 나감

    def test_max_positions(self):
        h = FakeHttp(fills={"0001": 10, "0002": 10}, avg={"0001": 10100, "0002": 10100})
        b, out = rb(h)
        b.buy("t", "A", order_n())
        b.buy("t", "B", order_n())
        self.assertIsNone(b.buy("t", "C", order_n()))
        self.assertIn("보유 종목 수 상한", out[-1]["note"])

    def test_close_update_once_up_only(self):
        p = {"entry": 10000, "initial_stop": 9400, "stop": 9400, "be": False, "opened": "2026-12-01", "box_low": None, "exit": None}
        bars = [{"date": f"2026-12-{d:02d}", "close": 11800 + d} for d in range(1, 12)]      # 마지막 종가 11,811 ≥ 10,000 + 3 x 600
        ch = R.close_update(p, bars)
        self.assertEqual((ch["stop"], ch["be"], ch["stop_day"]), (10000, True, "2026-12-11"))
        p.update(ch)
        self.assertEqual(R.close_update(p, bars), {})                                         # 같은 날 두 번째는 없음
        p2 = dict(p, stop=10500, be=False, stop_day=None)
        self.assertNotIn("stop", R.close_update(p2, bars))                                    # 아래로는 안 내림

    def test_switch_off_no_orders(self):
        from unittest import mock

        class DB:
            def __init__(self, *a):
                pass

            def select(self, t, q):
                if t == "sb_settings":
                    return [{"key": "live_enabled", "value": "off"}]
                if t == "sb_balance_snapshots":
                    return [{"total_value": 1_000_000}]
                return []
        h = FakeHttp()
        env = {"KIS_APP_KEY": "k", "KIS_APP_SECRET": "s", "SUPABASE_URL": "u", "SUPABASE_SERVICE_KEY": "x", "KIS_ACCOUNT": ACC}
        now = L.datetime(2026, 12, 11, 10, 0, tzinfo=L.KST)
        with mock.patch("bot.config.load_env", return_value=env), mock.patch("bot.supa.Supa", DB):
            with mock.patch("bot.kis.Kis", lambda *a: kis(h)), mock.patch.object(L, "now_kst", return_value=now):
                self.assertEqual(L.run_live(live=True), 0)                                   # 스위치 꺼짐 → 바로 끝
        self.assertFalse([c for c in h.calls if c[1] == "order-cash"])


if __name__ == "__main__":
    unittest.main()
