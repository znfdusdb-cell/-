"""py -m pytest -q bot/backtest — 네트워크 없이 합성 데이터로 룩어헤드·갭 손절·추격 금지 확인."""
import numpy as np
import pandas as pd

from bot.backtest import engine as E


def path(*legs):
    xs = [legs[0]]
    for target, n in zip(legs[1::2], legs[2::2]):
        xs += list(np.linspace(xs[-1], target, n + 1)[1:])
    return np.array(xs)


def vcp_series():
    return path(50, 100, 200, 80, 15, 96, 15, 86.4, 10, 95, 10, 90.25, 8, 93, 6)   # 20% → 10% → 5% 수축


def test_vcp_pivot_found_and_fixed_at_t_minus_1():
    c = vcp_series()
    days = pd.bdate_range("2020-01-01", periods=len(c))
    p = E.Params()
    pv = E.vcp_pivot(c[-252:], c[-252:], days[-252:], p)
    assert pv is not None and abs(pv - 95) < 1e-6
    # t일에 큰 돌파 봉이 와도 t-1까지 창으로 구한 피봇은 같다
    c2 = np.append(c, 120.0)
    assert E.vcp_pivot(c2[-253:-1], c2[-253:-1], days[-252:], p) == pv
    assert E.vcp_pivot(c[-252:], c[-252:], days[-252:], E.Params(shrink=0.4)) is None   # 수축비 0.5 > 0.4


def panel(o, h, lo, c, v=None):
    days = pd.bdate_range("2021-01-01", periods=len(c))
    f = lambda x: pd.DataFrame({"000010": np.asarray(x, float)}, index=days)  # noqa: E731
    pn = {"open": f(o), "high": f(h), "low": f(lo), "close": f(c), "volume": f(v if v is not None else [1000] * len(c))}
    pn["halt"] = pn["volume"] <= 0
    return pn, days


def test_signals_use_window_ending_t_minus_1(monkeypatch):
    n = 300
    c = np.linspace(50, 100, n)
    pn, days = panel(c, c, c, c, [1000] * (n - 1) + [5000])
    f = {"elig": pn["close"] > 0, "vavg50": pn["volume"].rolling(50).mean().shift(1), "rs": pn["close"] * 0 + 90, "ma50": pn["close"]}
    ms = pd.DataFrame({"KS11_close": c}, index=days)
    seen = []

    def fake(h, lo, d, p):
        seen.append((d[-1], h[-1]))
        return h[-1]
    monkeypatch.setattr(E, "vcp_pivot", fake)
    s = E.signals(pn, f, {"000010": "KS11"}, ms, E.Params(), 1.25, days[0])
    assert seen and seen[-1][0] == days[-2] and seen[-1][1] == c[-2]
    assert list(s["t"]) == [n - 1]


def sim(o, h, lo, c, pivot=100.0):
    pn, days = panel(o, h, lo, c)
    f = {"ma20": pn["close"] * 0}
    ms = pd.DataFrame({"state": ["trade"] * len(c)}, index=days)
    sigs = pd.DataFrame([(1, 0, pivot, 3.0, 90)], columns=["t", "j", "pivot", "vr", "rs"])
    return E.simulate(pn, f, sigs, ms, E.Params(costs=False), days[1])


def test_gap_down_stop_fills_at_open():
    # t=1 신호 → t=2 시가 101 체결, 종가 102로 손절 95.88 → t=3 시가 90 갭하락 → 손절가가 아니라 시가 90 체결
    r = sim([100, 100, 101, 90, 90], [101, 101, 103, 91, 91], [99, 99, 100, 88, 88], [100, 101, 102, 89, 89])
    assert len(r.trades) == 1
    t = r.trades[0]
    assert t["why"] == "손절" and t["entry_px"] == 101 and t["exit_px"] == 90
    assert t["gap_stop"] and abs(t["gap_cost"] - (102 * 0.94 - 90) / 101) < 1e-9   # 손절가 95.88 대비 더 잃은 몫(AQ)


def test_intraday_stop_fills_at_stop_price():
    r = sim([100, 100, 101, 100, 100], [101, 101, 103, 101, 101], [99, 99, 100, 94, 94], [100, 101, 102, 95, 95])
    assert r.trades[0]["exit_px"] == 102 * 0.94   # 진입일 종가로 갱신된 손절선(T-A)
    assert not r.trades[0]["gap_stop"] and r.trades[0]["gap_cost"] == 0


def test_chase_and_gap_down_cancelled():
    r = sim([100, 100, 103.5, 104, 104], [101, 101, 105, 105, 105], [99, 99, 103, 103, 103], [100, 101, 104, 104, 104])
    assert not r.trades and r.unfilled["추격금지"] == 1
    r = sim([100, 100, 99, 99, 99], [101, 101, 100, 100, 100], [99, 99, 98, 98, 98], [100, 101, 99, 99, 99])
    assert not r.trades and r.unfilled["갭다운"] == 1


def sim2(o, h, lo, c, t_sig, pivot=100.0, **kw):
    pn, days = panel(o, h, lo, c)
    f = {"ma20": pn["close"] * 0 + kw.pop("ma20", 0)}
    ms = pd.DataFrame({"state": ["trade"] * len(c)}, index=days)
    sigs = pd.DataFrame([(t_sig, 0, pivot, 3.0, 90, True)], columns=["t", "j", "pivot", "vr", "rs", "close_break"])
    return E.simulate(pn, f, sigs, ms, E.Params(costs=False, **kw), days[1])


def test_v2_intraday_fills_at_pivot_same_day():
    # t=2 시가 99(피봇 아래) 고가 104 → 장중 돌파, 피봇 100에 체결. v1(next_open)이면 t=3 시가에 체결
    o, h, lo, c = [100, 100, 99, 101, 101], [101, 101, 104, 102, 102], [99, 99, 98, 100, 100], [100, 100, 103, 101, 101]
    r = sim2(o, h, lo, c, 2, entry_mode="intraday", stop_mode="breakeven", ma20_days=3)
    assert not r.trades and r.exposure.iloc[1] > 0          # exposure 는 days[1] 부터 → iloc[1] = t=2
    r1 = sim2(o, h, lo, c, 2)   # v1: t=3 시가 101 체결
    assert r1.exposure.iloc[1] == 0 and r1.exposure.iloc[2] > 0


def test_v2_intraday_chase_blocked_when_open_above():
    r = sim2([100, 100, 104, 104, 104], [101, 101, 106, 105, 105], [99, 99, 103, 103, 103], [100, 100, 105, 104, 104], 2, entry_mode="intraday")
    assert r.unfilled["추격금지"] == 1 and not r.trades


def test_v2_breakeven_stop_not_trailing():
    # 체결 100(t=2) → t=3 종가 107(+1R) → 손절 본전 100 → t=4 저가 99 → 100에 손절 (trail94 였으면 107x0.94=100.58)
    o, h, lo, c = [100, 100, 99, 106, 101, 101], [101, 101, 104, 108, 102, 102], [99, 99, 98, 105, 99, 99], [100, 100, 103, 107, 100, 100]
    r = sim2(o, h, lo, c, 2, entry_mode="intraday", stop_mode="breakeven", be_r=1.0)
    assert r.trades and r.trades[0]["why"] == "손절" and abs(r.trades[0]["exit_px"] - 100) < 1e-9
    r = sim2(o, h, lo, c, 2, entry_mode="intraday", stop_mode="trail94")
    assert abs(r.trades[0]["exit_px"] - 107 * 0.94) < 1e-9


def test_v3_breakeven_waits_for_3R():
    # v3 기본 be_r=3: +7%(1R대)로는 본전 안 올림 → t=4 저가 99 에서 안 팔림. +18%(3R) 종가 뒤에야 본전
    o, h, lo, c = [100, 100, 99, 106, 101, 101], [101, 101, 104, 108, 102, 102], [99, 99, 98, 105, 99, 99], [100, 100, 103, 107, 100, 100]
    assert not sim2(o, h, lo, c, 2, entry_mode="intraday", stop_mode="breakeven").trades
    o, h, lo, c = [100, 100, 99, 115, 101, 101], [101, 101, 104, 119, 102, 102], [99, 99, 98, 114, 99, 99], [100, 100, 103, 118, 100, 100]
    r = sim2(o, h, lo, c, 2, entry_mode="intraday", stop_mode="breakeven")
    assert r.trades and abs(r.trades[0]["exit_px"] - 100) < 1e-9


def test_v3_tt6_needs_30pct_above_52w_low():
    n = 300
    c = np.r_[np.linspace(100, 100, 40), np.linspace(100, 128, n - 40)]       # 52주 저가 100 → 종가 128 (+28%)
    pn, _ = panel(c, c, c, c)
    assert not E.features(pn, E.Params(rs_min=0, min_price=0, min_turnover=0))["elig"].iloc[-1, 0]
    assert E.features(pn, E.Params(rs_min=0, min_price=0, min_turnover=0, tt6_low=0.25))["elig"].iloc[-1, 0]


def test_v2_ma20_three_days():
    # ma20=200 (항상 아래). 1일 모드면 체결 다음날 청산, 3일 모드면 3일 연속 뒤 청산
    o = h = lo = c = [100, 100, 100, 100, 100, 100, 100, 100]
    r1 = sim2(o, [101] * 8, [99] * 8, c, 2, entry_mode="intraday", ma20=200, ma20_days=1)
    r3 = sim2(o, [101] * 8, [99] * 8, c, 2, entry_mode="intraday", ma20=200, ma20_days=3)
    assert r1.trades[0]["days"] == 1 and r3.trades[0]["days"] == 3


def test_v2_take_profit_half_at_2R():
    o, h, lo, c = [100, 100, 99, 105, 100, 100], [101, 101, 104, 113, 101, 101], [99, 99, 98, 104, 99.5, 99.5], [100, 100, 103, 112, 100, 100]
    r = sim2(o, h, lo, c, 2, entry_mode="intraday", stop_mode="breakeven", take_profit=True)
    assert len(r.trades) == 1                     # v3: 절반 익절 + 나머지 본전 손절 = 포지션 1건 (v2는 2행으로 두 번 셌다)
    t = r.trades[0]
    assert t["tp"] and t["why"] == "손절" and abs(t["net"] - (0.5 * 0.12 + 0.5 * 0.0)) < 0.002 and abs(t["exit_px"] - 106) < 0.1


# ---- 일감 C: 시장 변수 ----
from dataclasses import fields  # noqa: E402
from functools import partial  # noqa: E402

from bot.backtest import gate, markets, run_market  # noqa: E402

RULES = ("K", "chase", "stop", "slot", "max_pos", "rs_min", "shrink", "last_t_max", "zz", "slope_min", "entry_mode", "stop_mode", "ma20_days", "take_profit", "cooldown",
         "tt6_low", "be_r")


def test_kr_params_equal_v2_defaults():
    p = E.Params()
    assert p.market == "KR"
    assert (p.fee, p.tax, p.slip_buy, p.slip_sell, p.slip_stop, p.capital, p.min_price, p.min_turnover, p.limit_up) == (
        0.00015, 0.0025, 0.001, 0.001, 0.002, 1e8, 1000, 1e9, 0.295)


def test_rule_numbers_do_not_branch_by_market():
    kr, us = E.Params(market="KR"), E.Params(market="US")
    assert all(getattr(kr, k) == getattr(us, k) for k in RULES)
    assert {f.name for f in fields(E.Params)} >= set(RULES)
    assert us.limit_up is None and us.capital != kr.capital


def test_gate_pass_wait_and_bias():
    days = pd.bdate_range("2015-01-01", "2026-10-30")
    eq = pd.Series(np.linspace(1e8, 1.1e8, len(days)), index=days)
    mk = lambda net, n, at: [{"entry": pd.Timestamp(at), "net": net, "R": net / 0.06, "gross": net, "exit": pd.Timestamp(at), "days": 5, "why": "20일선"}] * n  # noqa: E731
    r = E.Result(trades=mk(0.004, 80, "2018-01-02") + mk(0.004, 30, "2025-01-02"), equity=eq, exposure=eq * 0)
    assert gate.verdict(r, False)[0] == "PASS"
    assert gate.verdict(r, True)[0] == "WAIT"                 # 0.4% < 0 + 0.5%p
    r.trades = mk(0.01, 120, "2018-01-02")                    # 최근 2년 거래 없음 → WAIT
    assert gate.verdict(r, False)[0] == "WAIT"


def test_run_market_us_dummy(tmp_path, monkeypatch):
    monkeypatch.setattr(run_market.data, "CACHE", tmp_path)
    monkeypatch.setattr(markets, "dummy_data", partial(markets.dummy_data, n=8))
    assert run_market.main(["--market", "US", "--dummy"]) == 0
    txt = (tmp_path / "out" / "report_US_dummy.txt").read_text(encoding="utf-8")
    assert "[시장] US 통화 USD" in txt and "생존편향 있음" in txt and txt.count("→ WAIT") + txt.count("→ PASS") == 7



# ---- v4: DART 포인트인타임 실적 거름 (가짜 자료) ----
from bot.backtest import run_v4  # noqa: E402
from bot.backtest.fundamentals import Fundamentals  # noqa: E402


def frow(pe, acct, v3, af, fs="CFS", origin="reported", code="000010", cum=None):
    return {"code": code, "period_end": pe, "account": acct, "value_3m": "" if v3 is None else str(v3), "value_cum": "" if cum is None else str(cum),
            "fs_div": fs, "available_from": af, "value_origin": origin, "rcept_no": "r"}


def quarters(op_now=130, op_prev_q=130, fs_now="CFS", prior_op=100, extra=()):
    """2023-06 / 2023-03 분기와 전년 같은 분기. 2023-06 값은 2023-08-15부터 보임."""
    return Fundamentals([
        frow("2022-03-31", "op", 100, "2022-05-16"), frow("2022-03-31", "rev", 100, "2022-05-16"),
        frow("2022-06-30", "op", prior_op, "2022-08-16"), frow("2022-06-30", "rev", 100, "2022-08-16"),
        frow("2023-03-31", "op", op_prev_q, "2023-05-16"), frow("2023-03-31", "rev", 110, "2023-05-16"),
        frow("2023-06-30", "op", op_now, "2023-08-15", fs=fs_now), frow("2023-06-30", "rev", 110, "2023-08-15", fs=fs_now), *extra])


def test_v4_visible_only_from_available_from():
    fd = quarters()
    assert fd.judge("000010", "2023-08-15", "E1")["fin_period_end"] == "2023-06-30"
    r = fd.judge("000010", "2023-08-14", "E1")                # 전날엔 2023-06 분기가 안 보임 → 2023-03 분기로 판정
    assert r["fin_period_end"] == "2023-03-31" and r["ok"] and abs(r["op_yoy"] - 0.30) < 1e-9


def test_v4_amendment_switches_on_amend_date():
    fd = quarters(op_now=110, extra=(frow("2023-06-30", "op", 140, "2023-09-20"),))   # 최초 +10%(탈락) → 정정 +40%
    assert fd.judge("000010", "2023-09-19", "E1")["reason"] == "below"
    r = fd.judge("000010", "2023-09-20", "E1")
    assert r["ok"] and abs(r["op_yoy"] - 0.40) < 1e-9 and r["fin_available_from"] == "2023-09-20"


def test_v4_fs_div_mismatch_and_prior_le0():
    assert quarters(fs_now="OFS").judge("000010", "2023-09-01", "E1")["reason"] == "fs_div_mismatch"
    r = quarters(prior_op=-5).judge("000010", "2023-09-01", "E1")
    assert r["reason"] == "prior_le0" and not r["ok"]             # 흑자전환은 통과 아님
    assert quarters(prior_op=0).judge("000010", "2023-09-01", "E1")["reason"] == "prior_le0"


def test_v4_derived_q4_and_missing_q4():
    base = [frow("2021-12-31", "op", 100, "2022-03-20", origin="derived_q4"), frow("2021-12-31", "rev", 100, "2022-03-20", origin="derived_q4"),
            frow("2022-12-31", "op", None, "2023-03-20", cum=999), frow("2022-12-31", "rev", None, "2023-03-20", cum=999)]
    fd = Fundamentals(base + [frow("2022-12-31", "op", 150, "2023-03-20", origin="derived_q4"), frow("2022-12-31", "rev", 120, "2023-03-20", origin="derived_q4")])
    r = fd.judge("000010", "2023-04-01", "E1")
    assert r["ok"] and abs(r["op_yoy"] - 0.5) < 1e-9
    r = Fundamentals(base).judge("000010", "2023-04-01", "E1")    # 4분기 누적 줄만 있고 derived_q4 없음 → 없음
    assert r["reason"] == "no_data" and r["fin_period_end"] == "2022-12-31"


def test_v4_stale_and_empty_available_from():
    fd = quarters()
    assert fd.judge("000010", "2024-01-17", "E1")["reason"] == "stale"      # 2023-06-30 + 200일 초과
    assert fd.judge("000010", "2024-01-16", "E1")["reason"] != "stale"
    fd = Fundamentals([frow("2023-06-30", "op", 130, ""), frow("2022-06-30", "op", 100, "2022-08-16")])
    assert fd.judge("000010", "2023-09-01", "E1")["fin_period_end"] == "2022-06-30"   # 빈 available_from 줄은 버림


def test_v4_e2_and_eu():
    fd = quarters(op_now=130, op_prev_q=110)                     # 최근 +30%, 앞 분기 +10%
    assert fd.judge("000010", "2023-09-01", "E1")["ok"]
    r = fd.judge("000010", "2023-09-01", "E2")
    assert r["reason"] == "below" and abs(r["prev_op_yoy"] - 0.10) < 1e-9
    fd = quarters(op_now=130, op_prev_q=145)                     # +30% / +45%
    assert fd.judge("000010", "2023-09-01", "E2")["ok"]
    assert fd.judge("000010", "2023-09-01", "EU", bull=False)["ok"]       # 강세장 아니면 25%
    assert fd.judge("000010", "2023-09-01", "EU", bull=True)["reason"] == "below"   # 강세장 40% → 최근 +30% 탈락
    assert quarters(op_now=150, op_prev_q=145).judge("000010", "2023-09-01", "EU", bull=True)["ok"]


def test_v4_nodata_pass_only_for_uncomputable():
    fd = quarters(fs_now="OFS")
    assert not fd.judge("000010", "2023-09-01", "E2")["ok"]
    assert fd.judge("000010", "2023-09-01", "E2", nodata_pass=True)["ok"]
    assert fd.judge("999999", "2023-09-01", "E2", nodata_pass=True)["ok"]
    assert not quarters(op_now=105).judge("000010", "2023-09-01", "E2", nodata_pass=True)["ok"]   # below 는 그대로 탈락


def test_v4_l3_reproduction_check():
    rep = "[1] 사다리\nL3 +20일선 3일 | 381 | 28.9% | 21.61% | -5.46% | 3.96 | 2.35% (2.94%) | 0.392 | 15.0 | 12.9% | -35.7% | 기간 | 34.9%\n"
    assert run_v4.v3_numbers(rep) == ("381", "12.9%", "-35.7%")
    assert run_v4.reproduces(("381", "12.9%", "-35.7%"), rep)[0]
    assert not run_v4.reproduces(("380", "12.9%", "-35.7%"), rep)[0]
    assert not run_v4.reproduces(("381", "12.9%", "-35.7%"), "")[0]


def test_v4_ladder_keeps_v3_rules():
    lad = {n: (kw, mode, ndp, j) for n, kw, mode, ndp, j, _ in run_v4.LADDER_V4}
    assert lad["L3 v3 기준선"][0] == dict(run_v4.LADDER)["L3 +20일선 3일"] and lad["L3 v3 기준선"][1] is None
    assert [lad[n][1] for n in ("L7 L3+E1", "L8 L3+E2", "L9 L8+EU", "L10 L6+E2")] == ["E1", "E2", "EU", "E2"]
    assert lad["L10 L6+E2"][0]["rs_min"] == 90 and lad["L8n 민감도(참고)"][2] and not lad["L8n 민감도(참고)"][3]
    p = E.Params()
    assert (p.stop, p.be_r, p.tt6_low, gate.MDD_MAX, gate.N_MIN) == (0.06, 3.0, 0.30, 0.15, 100)
