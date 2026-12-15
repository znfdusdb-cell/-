"""python3 -m unittest bot.test_fix_1215 — 12/15 고장 수정 시험(네트워크 없음).
1) 토큰: 만료 시각을 한국시간으로 비교, 오래 도는 프로세스도 만료 전 새로 받음, EGW00123 이면 한 번 새로 받아 다시 묻기
2) CD-1(연습): 손실 매도한 날 신규 연습 매수 막기 — 11/25 파수AI·12/9 심텍 실제 숫자
3) 본전 손절 표시 — 심텍 6,760 매수 → 12/3 +3R(7,977) → 6,750 매도
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta

os.environ.setdefault("SWINGBOT_HOME", tempfile.mkdtemp())
from bot import kis as K  # noqa: E402
from bot.live import audit as A  # noqa: E402
from bot.live import loop as L  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"


class Http:
    """가짜 한투: 받은 토큰마다 만료 시각(한국시간)을 정해 두고, 만료됐으면 EGW00123."""
    def __init__(self, now, life=timedelta(hours=24)):
        self.now, self.life, self.issued, self.dead = now, life, [], set()

    def __call__(self, method, url, headers, body):
        if url.endswith("/oauth2/tokenP"):
            tok = f"T{len(self.issued)}"
            self.issued.append(tok)
            return {"access_token": tok, "access_token_token_expired": (self.now() + self.life).strftime(FMT)}
        tok = headers["authorization"].split()[1]
        if tok in self.dead:
            return {"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "기간이 만료된 token 입니다."}
        return {"rt_cd": "0", "output": {"stck_prpr": "5810", "acml_vol": "1"}}


class Token(unittest.TestCase):
    def setUp(self):
        if K.TOKEN_FILE.exists():
            K.TOKEN_FILE.unlink()
        self._now = K._now_kst

    def tearDown(self):
        K._now_kst = self._now

    def test_file_expiry_compared_in_kst(self):
        # 12/15 아침 고장 재현: 파일 토큰이 한국시간 12/15 09:00 만료. 서버 시계가 UTC 00:04(=한국 09:04)여도 만료로 본다
        K.TOKEN_FILE.write_text(json.dumps({"token": "OLD", "expires": "2026-12-15T09:00:00", "app_key_tail": "123456"}))
        K._now_kst = lambda: datetime(2026, 12, 15, 9, 4)
        h = Http(K._now_kst)
        k = K.Kis("key123456", "s", http=h)
        self.assertEqual(k.token(), "T0")             # 예전 코드는 datetime.now()(UTC 00:04)와 비교해 OLD 를 썼다
        self.assertEqual(k.price("150900")["price"], 5810)

    def test_long_process_renews_before_expiry(self):
        t = [datetime(2026, 12, 15, 8, 50)]
        K._now_kst = lambda: t[0]
        h = Http(lambda: t[0], life=timedelta(hours=1, minutes=30))
        k = K.Kis("key123456", "s", http=h)
        self.assertEqual(k.token(), "T0")
        t[0] += timedelta(minutes=31)                 # 만료 1시간 전 안쪽 → 같은 프로세스에서도 새로 받음
        k._issued_at -= 1000   # 1분 제한 지난 것으로
        self.assertEqual(k.token(), "T1")

    def test_egw00123_renews_once_and_retries(self):
        K._now_kst = lambda: datetime(2026, 12, 15, 9, 4)
        h = Http(K._now_kst)
        k = K.Kis("key123456", "s", http=h)
        k.token()
        h.dead.add("T0")                               # 한투가 T0 을 만료로 본다(시계가 어긋난 경우 등)
        k._issued_at -= 1000   # 1분 제한 지난 것으로
        self.assertEqual(k.price("036710")["price"], 5810)
        self.assertEqual(h.issued, ["T0", "T1"])

    def test_dead_twice_raises_no_storm(self):
        K._now_kst = lambda: datetime(2026, 12, 15, 9, 4)
        h = Http(K._now_kst)
        k = K.Kis("key123456", "s", http=h)
        k.token()
        h.dead.update({"T0", "T1"})
        k._issued_at -= 1000   # 1분 제한 지난 것으로
        with self.assertRaises(K.KisError):
            k.price("036710")
        with self.assertRaises(K.KisError):           # 61초 안엔 발급을 다시 부르지 않는다
            k.price("036710")
        self.assertEqual(h.issued, ["T0", "T1"])


class PracticeFix(unittest.TestCase):
    W = {"code": "053800", "pivot": 127000, "vol50": 10_000}

    def test_cd1_blocks_buy_on_loss_day(self):
        # 11/25 09:00:06 파수AI 219주 매수가 6,220(손절선 5,846.8) → 5,810 손절 → 같은 날 09:11 안랩 매수는 막혀야 한다
        out = []
        b = L.Book({"150900": {"entry": 6220, "qty": 219, "stop": 5846.8, "initial_stop": 5846.8, "be": False,
                               "opened": "2026-11-19", "box_low": None, "exit": None}}, out.append)
        self.assertEqual(b.on_price("2026-11-25T09:00:06+09:00", "150900", 5810, "09:00"), "EX-1")
        self.assertEqual(out[0]["rule_text"], L.RULE_TEXT["EX-1"])
        self.assertIn("2026-11-25", b.loss_days)
        ts = "2026-11-25T09:11:18+09:00"
        gate = lambda c, p: [f"CD-1(연습): 오늘 연습 손실 확정 ({ts[:10]})"] if ts[:10] in b.loss_days else []
        v, why, _ = L.entry_check(self.W, 127600, 6_000, "09:11", 6_160_000, gate)
        self.assertEqual(v, "skip")
        self.assertIn("CD-1", why)
        ts = "2026-11-26T09:11:18+09:00"               # 다음 거래일은 풀림(쿨다운 1거래일)
        v, _, _ = L.entry_check(self.W, 127600, 6_000, "09:11", 6_160_000, gate)
        self.assertEqual(v, "order")

    def test_breakeven_stop_label_and_no_cd1_at_even(self):
        # 심텍홀딩스 190주 @6,760, 손절 6,354.4 → 12/3 고가 8,220 ≥ +3R 7,977.2 → 손절선 6,760
        out = []
        b = L.Book({}, out.append)
        _, _, n = L.entry_check({"code": "036710", "pivot": 6700, "vol50": 1000}, 6760, 1000, "10:30", 6_160_000)
        b.buy("2026-11-27T10:30:35+09:00", "036710", n)
        self.assertEqual(b.on_price("2026-12-03T15:05:45+09:00", "036710", 8220, "15:05"), "EX-3")
        self.assertEqual(b.pos["036710"]["stop"], 6760)
        self.assertEqual(b.on_price("2026-12-08T10:00:00+09:00", "036710", 6760, "10:00"), "EX-1")
        self.assertEqual((out[1]["rule_id"], out[1]["rule_text"]), ("EX-1", L.BE_STOP_TEXT))
        self.assertEqual(A.check(out[1]), [])
        self.assertEqual(b.loss_days, set())           # 본전(0원)은 손실 확정 아님
        b2 = L.Book({}, [].append)                     # 6,750(10원 아래)은 손실 → 그날 막힘
        b2.pos["036710"] = dict(stop=6760, entry=6760, initial_stop=6354.4, qty=190, be=True, opened="", box_low=None, exit=None)
        b2.on_price("2026-12-09T09:00:54+09:00", "036710", 6750, "09:00")
        self.assertEqual(b2.loss_days, {"2026-12-09"})

    def test_loss_days_restored_from_orders(self):
        class DB:
            def select(self, t, q):
                assert t == "sb_orders_log" and "source=eq.practice" in q and "side=eq.sell" in q
                return [{"ts": "2026-12-09T00:00:54+00:00", "price": 6750, "note": json.dumps({"entry": 6760})}]
        from datetime import date
        self.assertEqual(L.practice_loss_days(DB(), date(2026, 12, 9)), {"2026-12-09"})


if __name__ == "__main__":
    unittest.main()
