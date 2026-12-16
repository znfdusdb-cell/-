"""python3 -m unittest bot.test_history — 과거 자료 수집(가짜 응답, 네트워크 없음)."""
import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("SWINGBOT_HOME", tempfile.mkdtemp())
from bot import daily, dart, history as H, kis as K  # noqa: E402

KEY = "SECRETKEY0123456789"
TODAY = date(2016, 6, 1)


class FakeKis:
    """평일 전부를 거래일로 치고, 한 번에 최신 50건만 준다."""
    def __init__(self, name="VKOSPI", first=H.START, fail_before=None):
        self.name, self.first, self.fail_before, self.pages = name, first, fail_before, []

    def index_page(self, code, s, e):
        if self.fail_before and s < self.fail_before:
            raise K.KisError("오류")
        out, d = [], e
        while d >= max(s, self.first):
            if d.weekday() < 5:
                out.append({"date": d.isoformat(), "close": 15.5})
            d -= timedelta(days=1)
        self.pages.append(len(out))
        out = out[:50]
        return (self.name if code == H.VKOSPI else "종합"), out + out[-1:]      # 마지막 줄은 일부러 중복


def acct(corp, y, rp, name, fs, no, th, add=None, fr=None, fr_add=None):
    end = {"11013": "03.31", "11012": "06.30", "11014": "09.30", "11011": "12.31"}[rp]
    return {"corp_code": corp, "account_nm": name, "fs_div": fs, "sj_div": "IS", "rcept_no": no, "thstrm_amount": th, "thstrm_add_amount": add,
            "frmtrm_amount": fr, "frmtrm_add_amount": fr_add, "thstrm_dt": f"{y}.01.01 ~ {y}.{end}", "frmtrm_dt": f"{y - 1}.01.01 ~ {y - 1}.{end}"}


OP = "영업이익"
ACNT = {
    ("2015", "11013"): [acct("C1", 2015, "11013", OP, "OFS", "20150515000001", "1", "1"),
                        acct("C1", 2015, "11013", OP, "CFS", "20150515000001", "10", "10", "999", "8")],
    ("2015", "11012"): [acct("C1", 2015, "11012", OP, "CFS", "20150814000001", "20", "30", "999", "18")],
    ("2015", "11014"): [acct("C1", 2015, "11014", OP, "CFS", "20160408000009", "30", "60"),          # 정정본(금요일 접수)
                        acct("C1", 2015, "11014", "매출액", "OFS", "20160408000009", "300", "600")],
    ("2015", "11011"): [acct("C1", 2015, "11011", OP, "CFS", "20160330000001", "100", None, "70"),
                        acct("C1", 2015, "11011", "매출액", "CFS", "20160330000001", "1,000")],
    ("2016", "11013"): [acct("C1", 2016, "11013", OP, "CFS", "20160516000099", "11", "11")],         # 목록에 없는 접수번호
}
LIST = [("20150515000001", "분기보고서 (2015.03)"), ("20150814000001", "반기보고서 (2015.06)"), ("20151116000001", "분기보고서 (2015.09)"),
        ("20160408000009", "[기재정정]분기보고서 (2015.09)"), ("20160330000001", "사업보고서 (2015.12)")]


class FakeDart:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        q = dict(urllib.parse.parse_qsl(url.split("?")[1]))
        if "corpCode.xml" in url:
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as z:
                z.writestr("CORPCODE.xml", "<result><list><corp_code>C1</corp_code><stock_code>005930</stock_code></list></result>")
            return b.getvalue()
        if "list.json" in url:
            assert q["last_reprt_at"] == "N"
            i = int(q["page_no"]) - 1          # 두 쪽으로 나눠 준다
            return json.dumps({"status": "000", "total_page": 2, "list": [{"rcept_no": n, "rcept_dt": n[:8], "report_nm": m} for n, m in (LIST[:3], LIST[3:])[i]]}).encode()
        rows = ACNT.get((q["bsns_year"], q["reprt_code"]))
        return json.dumps({"status": "000", "list": rows} if rows else {"status": "013"}).encode()


class T(unittest.TestCase):
    def setUp(self):
        self.bt = Path(tempfile.mkdtemp()) / "bt"
        self.con = H.open_db(self.bt)
        self.addCleanup(self.con.close)
        for p in (mock.patch.object(H, "PAUSE", 0), mock.patch.object(H, "RETRY_WAITS", (0, 0, 0))):   # 재시도 대기도 0초
            p.start()
            self.addCleanup(p.stop)
        (self.bt / "universe.csv").write_text("code,name,market,delisted\n005930,a,KOSPI,\n999990,b,KOSPI,2016-01-04\n", encoding="utf-8")

    def status(self):
        s = io.StringIO()
        with contextlib.redirect_stdout(s):
            H.status(self.bt)
        return s.getvalue()

    def rows(self, http=None):
        H.collect_dart(self.con, KEY, FakeKis(), self.bt, TODAY, http or FakeDart())
        return {(r["bsns_year"], r["reprt_code"], r["account"], r["value_origin"]): r for r in H.read_csv(self.bt / "dart_fin.csv")}

    # ---------- VKOSPI ----------
    def test_vkospi_pages_and_dedup(self):
        k = FakeKis(first=date(2015, 3, 2))
        with contextlib.redirect_stdout(io.StringIO()):
            H.collect_vkospi(self.con, k, self.bt, TODAY)
        self.assertLessEqual(max(k.pages), 50)                 # 한 번에 50건을 넘게 묻지 않는다
        d = [r["date"] for r in H.read_csv(self.bt / "vkospi.csv")]
        self.assertEqual(d, sorted(set(d)))
        self.assertEqual((d[0], d[-1]), ("2015-03-02", "2016-05-31"))      # 나오는 구간만, 어제까지
        want = sum((date(2015, 3, 2) + timedelta(days=i)).weekday() < 5 for i in range((TODAY - date(2015, 3, 2)).days))
        self.assertEqual(len(d), want)
        n = len(k.pages)
        H.collect_vkospi(self.con, k, self.bt, TODAY)
        self.assertEqual(len(k.pages), n)                      # 끝나면 다시 안 돈다

    def test_vkospi_name_mismatch_not_saved(self):
        for name in ("코스피200", "VKOSPI200", None):
            with self.assertRaises(ValueError):
                H.collect_vkospi(self.con, FakeKis(name=name), self.bt, TODAY)
        self.assertFalse((self.bt / "vkospi.csv").exists())

    def test_vkospi_shorter_retry_keeps_file(self):
        def run(before):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(RuntimeError):     # 거래일 쪽도 끊긴다
                H.collect_vkospi(self.con, FakeKis(fail_before=before), self.bt, TODAY)
            return len(H.read_csv(self.bt / "vkospi.csv"))
        n = run(date(2015, 6, 1))
        self.assertGreater(n, 100)
        self.assertEqual(run(date(2016, 2, 1)), n)
        self.assertIsNone(H.get(self.con, "vkospi_done"))
        self.assertIsNone(H.get(self.con, "days"))             # 끊긴 달력은 저장하지 않는다

    def test_kis_index_request(self):
        seen = {}

        def http(m, u, h, b):
            seen.update(u=u, tr=h["tr_id"])
            return {"rt_cd": "0", "output1": {"hts_kor_isnm": "VKOSPI"}, "output2": [{"stck_bsop_date": "20160104", "bstp_nmix_prpr": "21.37"}, {}]}
        k = K.Kis("key123456", "s", http=http)
        k._token = "T"
        self.assertEqual(k.index_page("0503", date(2016, 1, 1), date(2016, 1, 5)), ("VKOSPI", [{"date": "2016-01-04", "close": 21.37}]))
        self.assertEqual(seen["tr"], "FHKUP03500100")
        self.assertIn("FID_COND_MRKT_DIV_CODE=U&FID_INPUT_ISCD=0503", seen["u"])

    # ---------- DART ----------
    def test_amended_uses_amendment_date(self):
        r = self.rows()[("2015", "11014", "op", "reported")]
        self.assertEqual((r["rcept_dt"], r["first_rcept_dt"], r["is_amended"]), ("2016-04-08", "2015-11-16", "1"))
        self.assertEqual(r["available_from"], "2016-04-11")    # 금요일 접수 → 월요일
        self.assertEqual(r["period_end"], "2015-09-30")

    def test_consolidated_first(self):
        rows = self.rows()
        q1 = rows[("2015", "11013", "op", "reported")]
        self.assertEqual((q1["fs_div"], q1["value_3m"], q1["is_amended"], q1["available_from"]), ("CFS", "10", "0", "2015-05-18"))
        self.assertEqual(rows[("2015", "11014", "rev", "reported")]["fs_div"], "OFS")     # 연결이 없으면 별도

    def test_q4_derived_and_fs_mismatch(self):
        rows = self.rows()
        q4 = rows[("2015", "11011", "op", "derived_q4")]
        self.assertEqual((q4["value_3m"], q4["value_cum"], q4["rcept_dt"], q4["available_from"]), ("40", "", "2016-04-08", "2016-04-11"))   # 둘 중 늦은 날
        year = rows[("2015", "11011", "op", "reported")]
        self.assertEqual((year["value_3m"], year["value_cum"], year["available_from"]), ("", "100", "2016-03-31"))
        self.assertNotIn(("2015", "11011", "rev", "derived_q4"), rows)      # 연간 연결 - 3분기 별도 = 계산 안 함
        self.assertEqual(H.get(self.con, "build")["q4_fs_skip"], 1)

    def test_2014_comparative(self):
        rows = self.rows()
        h1 = rows[("2014", "11012", "op", "comparative")]
        self.assertEqual((h1["value_3m"], h1["value_cum"], h1["period_end"], h1["rcept_dt"]), ("", "18", "2014-06-30", "2015-08-14"))
        self.assertEqual(rows[("2014", "11011", "op", "comparative")]["available_from"], "2016-03-31")
        self.assertFalse([k for k in rows if k[0] == "2014" and k[3] != "comparative"])

    def test_no_date_left_blank(self):
        r = self.rows()[("2016", "11013", "op", "reported")]
        self.assertEqual((r["rcept_no"], r["rcept_dt"], r["first_rcept_dt"], r["is_amended"], r["available_from"]), ("20160516000099", "", "", "", ""))
        with self.con:                                         # 최초본이 목록에 없으면 최초 접수일도 비운다. 번호와 접수일이 다르면 둘 다 안 믿는다
            self.con.execute("delete from filings where rcept_no='20151116000001'")
            self.con.execute("update filings set rcept_dt='20150516' where rcept_no='20150515000001'")
        out, info = H.build(self.con, H.get(self.con, "plan"), H.get(self.con, "days"))
        q3 = next(x for x in out if (x["bsns_year"], x["reprt_code"], x["account"]) == (2015, "11014", "op"))
        self.assertEqual((q3["first_rcept_dt"], q3["is_amended"], q3["available_from"]), ("", 1, "2016-04-11"))
        q1 = next(x for x in out if (x["bsns_year"], x["reprt_code"]) == (2015, "11013"))
        self.assertEqual((q1["rcept_dt"], q1["available_from"], info["date_mismatch"]), ("", "", 1))

    def test_next_day_outside_calendar(self):
        days = ["2016-01-04", "2016-01-05"]
        self.assertEqual([H.next_day(days, d) for d in ("2015-12-30", "2016-01-04", "2016-01-05", "")], ["", "2016-01-05", "", ""])

    def test_daily_cap_resume_and_done(self):
        http, n = FakeDart(), 0
        with mock.patch.object(H, "DART_DAILY_CAP", 4):
            for i in range(10):
                try:
                    H.collect_dart(self.con, KEY, FakeKis(), self.bt, TODAY + timedelta(days=i), http)
                    break
                except H.Stop:
                    self.assertEqual(len(http.urls) - n, 4)
                    self.assertFalse((self.bt / "dart_fin.csv").exists())
                    with self.assertRaises(H.Stop):            # 같은 날 다시 돌려도 더 부르지 않는다
                        H.collect_dart(self.con, KEY, FakeKis(), self.bt, TODAY + timedelta(days=i), http)
                    self.assertEqual(len(http.urls) - n, 4)
                    n = len(http.urls)
        self.assertEqual(len(http.urls), len(set(http.urls)))  # 받은 것은 다시 받지 않는다
        self.assertEqual(len(http.urls), 1 + 7 + 2)            # 고유번호 + (2015 4개·2016 3개 보고서) + 목록 2쪽
        n = len(http.urls)
        H.collect_dart(self.con, KEY, FakeKis(), self.bt, TODAY, http)
        self.assertEqual(len(http.urls), n)
        s = self.status()
        for t in ("고유번호 못 찾음 1종목", "상장폐지 1", "접수일 없는 줄 1", "3개월 뜻 대조(1분기+2분기=반기 누적) 1/1", "완료"):
            self.assertIn(t, s)
        self.assertEqual([r["code"] for r in H.read_csv(self.bt / "dart_unmapped.csv")], ["999990"])

    def _calls_with_clock(self, env):
        """DART 호출 1건마다 가짜 시계가 7000초 간다. 네트워크·키 없음."""
        clock, inner = mock.Mock(), FakeDart()
        clock.now = 0.0
        clock.time = lambda: clock.now

        def http(url):
            clock.now += 7000
            return inner(url)
        with mock.patch.object(H, "time", clock), mock.patch.dict(os.environ, env):
            if "SWINGBOT_HIST_RUN_SECONDS" not in env:
                os.environ.pop("SWINGBOT_HIST_RUN_SECONDS", None)
            with self.assertRaises(H.Stop):
                H.collect_dart(self.con, KEY, FakeKis(), self.bt, TODAY, http)
        return len(inner.urls)

    def test_run_seconds_default_5h(self):
        self.assertEqual(H.RUN_SECONDS, 18000)
        self.assertEqual(self._calls_with_clock({}), 3)            # 0·7000·14000초에 부르고 21000초에서 멈춤

    def test_run_seconds_env_override(self):
        self.assertEqual(self._calls_with_clock({"SWINGBOT_HIST_RUN_SECONDS": "3600"}), 1)
        for bad in ("abc", "0", "-5"):                             # 잘못된 값은 기본값(5시간)
            with mock.patch.dict(os.environ, {"SWINGBOT_HIST_RUN_SECONDS": bad}):
                self.assertEqual(H.run_seconds(), 18000)

    def test_plan_without_universe_marks_bias(self):
        (self.bt / "universe.csv").unlink()
        stocks = [{"code": f"{i:05d}0"} for i in range(1, 1201)]
        with mock.patch.object(H.master, "load", lambda http: (stocks, {})):
            p = H.make_plan(self.bt, {"000010": "A", "777770": "B", "777775": "C"}, TODAY)
        self.assertEqual(p["corps"], {"000010": "A", "777770": "B"})
        self.assertIn("생존편향 있음", p["note"])
        self.assertEqual(len(p["unmapped"]), 1199)

    # ---------- 응답 깨짐 → 재시도 → 건너뛰고 계속 (12/16 'Unterminated string' 실측) ----------
    def _broken(self, bad, how="cut"):
        """bad(쿼리) 가 참인 호출만 망가뜨린다. cut=중간에 잘린 JSON, net=연결 끊김, limit=DART 020."""
        inner, hits = FakeDart(), []

        def http(url):
            q = dict(urllib.parse.parse_qsl(url.split("?")[1])) if "?" in url else {}
            if bad(q, len(hits)):
                hits.append(url)
                if how == "net":
                    raise ConnectionResetError("원격 호스트가 연결을 끊음 " + url)
                if how == "limit":
                    return json.dumps({"status": "020", "message": "요청 제한을 초과하였습니다."}).encode()
                return inner(url)[:-7]                                  # 끝이 잘린 응답 → JSONDecodeError
            return inner(url)
        return http, inner, hits

    def run_quiet(self, http, day=TODAY):
        s = io.StringIO()
        with contextlib.redirect_stdout(s):
            try:
                H.collect_dart(self.con, KEY, FakeKis(), self.bt, day, http)
                return s.getvalue(), None
            except H.Stop as e:
                return s.getvalue(), str(e)

    def test_cut_json_retry_then_ok(self):
        http, inner, hits = self._broken(lambda q, n: q.get("bsns_year") == "2015" and q.get("reprt_code") == "11012" and n < 2)
        with mock.patch.object(H, "RETRY_WAITS", (0, 0, 0)):
            out, stop = self.run_quiet(http)
        self.assertIsNone(stop)                                        # 두 번 깨지고 세 번째에 받음 → 끝까지 감
        self.assertEqual(len(hits), 2)
        self.assertIn("다시 1/3", out)
        self.assertIn(("2015", "11012", "op", "reported"), self.rows(inner))
        s = H.get(self.con, f"dartstat:{TODAY}")
        self.assertEqual((s["retries"], s["skipped"], s["errors"], s["calls"], s["ok"]), (2, 0, {"JSONDecodeError": 2}, 12, 10))
        self.assertEqual(H.get(self.con, f"calls:{TODAY}"), 12)        # 재시도도 하루 상한에 들어간다

    def test_cut_json_skip_continue_and_resume(self):
        always = lambda q, n: q.get("bsns_year") == "2015" and q.get("reprt_code") == "11013"  # noqa: E731
        http, inner, hits = self._broken(always)
        sleeps = []
        with mock.patch.object(H, "RETRY_WAITS", (1, 2, 3)), mock.patch.object(H.time, "sleep", sleeps.append):
            out, stop = self.run_quiet(http)
        self.assertEqual(len(hits), 4)                                 # 처음 1번 + 다시 3번
        self.assertEqual([x for x in sleeps if x], [1, 2, 3])
        self.assertIn("건너뛴 작업 1개(acnt:2015:11013:0)", stop)       # 실행 전체는 안 끝나고
        done = {r[0] for r in self.con.execute("select job from done")}
        self.assertNotIn("acnt:2015:11013:0", done)
        self.assertIn("acnt:2016:11012:0", done)                       # 뒤 작업과 공시목록까지 계속 받음
        self.assertIn("list:C1", done)
        self.assertFalse((self.bt / "dart_fin.csv").exists())          # 빠진 게 있으면 표를 만들지 않는다
        self.assertEqual(H.get(self.con, f"dartstat:{TODAY}")["skipped"], 1)
        n = len(inner.urls)
        out, stop = self.run_quiet(inner, TODAY + timedelta(days=1))   # 다음 실행: 건너뛴 것만 다시 집는다
        self.assertIsNone(stop)
        self.assertEqual(len(inner.urls) - n, 1)
        self.assertIn("2015-05-18", {r["available_from"] for r in H.read_csv(self.bt / "dart_fin.csv")})
        st = self.status()
        self.assertIn("재시도 3, 건너뜀 1, 오류 {'JSONDecodeError': 4}", st)
        self.assertIn("재시도 0, 건너뜀 0", st)
        self.assertNotIn(KEY, out + st)

    def test_network_drop_retry_key_masked(self):
        http, _, hits = self._broken(lambda q, n: q.get("page_no") == "1" and n < 4, how="net")
        with mock.patch.object(H, "RETRY_WAITS", (0, 0, 0)):
            out, stop = self.run_quiet(http)
        self.assertEqual(len(hits), 4)                                 # 목록 1쪽이 4번 다 끊김 → 그 회사 목록만 건너뜀
        self.assertIn("list:C1", stop)
        self.assertEqual(H.get(self.con, f"dartstat:{TODAY}")["errors"], {"ConnectionResetError": 4})
        self.assertNotIn(KEY, out + stop)
        self.assertEqual(self.con.execute("select count(*) from filings").fetchone()[0], 0)   # 반쪽 목록은 저장하지 않는다

    def test_dart_status_error_not_retried(self):
        http, _, hits = self._broken(lambda q, n: q.get("reprt_code") == "11013", how="limit")
        with mock.patch.object(H, "RETRY_WAITS", (0, 0, 0)), self.assertRaises(RuntimeError) as e:
            self.run_quiet(http)
        self.assertEqual(len(hits), 1)                                 # DART 가 준 한도 오류는 다시 부르지 않는다
        self.assertIn("020", str(e.exception))
        self.assertEqual(H.get(self.con, f"dartstat:{TODAY}")["errors"], {"status020": 1})

    # ---------- 실패·키 ----------
    def test_key_never_printed(self):
        def bad(url):
            raise ValueError("bad url " + url)
        with self.assertRaises(RuntimeError) as e:
            dart.multi(KEY, ["C1"], 2016, "11013", http=bad)
        self.assertNotIn(KEY, str(e.exception))
        self.assertIsNone(e.exception.__cause__)
        env = {"DART_API_KEY": KEY, "KIS_APP_KEY": "KISKEY0123456", "KIS_APP_SECRET": "KISSECRET0123", "SUPABASE_SERVICE_KEY": "SUPAKEY0123"}

        class BadKis:
            def index_page(self, *a):
                raise RuntimeError("appkey=KISKEY0123456 KISSECRET0123")
        s = io.StringIO()
        with mock.patch.object(H, "load_env", lambda: env), contextlib.redirect_stdout(s), contextlib.redirect_stderr(s):
            self.assertEqual(H.main([], kis=BadKis(), http=bad, bt=self.bt), 0)
        self.assertIn("VKOSPI 수집 실패", s.getvalue())
        self.assertIn("DART 수집 실패", s.getvalue())           # 앞 단계가 실패해도 DART 는 돈다
        for k in env.values():
            self.assertNotIn(k, s.getvalue())

    def test_daily_survives_history_failure(self):
        for err in (RuntimeError("crtfc_key=" + KEY), SystemExit("설정 없음")):
            order, s = [], io.StringIO()
            step = lambda n, rc=None: (lambda *a: order.append(n) or rc)  # noqa: E731
            with mock.patch.object(daily.scan, "main", step("scan")), mock.patch.object(daily.load_candles, "main", step("candles", 7)), \
                    mock.patch.object(daily.setups, "main", step("setups")), mock.patch.object(daily, "load_env", lambda: {"SUPABASE_URL": "x", "SUPABASE_SERVICE_KEY": "y"}), \
                    mock.patch.object(daily.exits, "mark_close_exits", step("exits")), mock.patch.object(daily.watch, "main", step("watch")), \
                    mock.patch.object(H, "main", side_effect=err) as m, contextlib.redirect_stdout(s):
                self.assertEqual(daily.main(), 7)
            self.assertEqual(order, ["scan", "candles", "setups", "exits", "watch"])
            m.assert_called_once()
            self.assertIn("과거 자료 수집 실패", s.getvalue())
            self.assertNotIn(KEY, s.getvalue())


if __name__ == "__main__":
    unittest.main()
