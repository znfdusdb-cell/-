"""py -m bot.backtest.run_v4 → v4 사다리(지시서 swingbot_backtest_v4_spec_2026-12-23): v3 엔진 + DART 포인트인타임 실적 거름(7장).
결과 ~/.swingbot_bt/out/report_v4.txt, trades_v4.csv (레포 밖). 원자료 ~/.swingbot_bt/dart_fin.csv·vkospi.csv 는 레포에 올리지 않는다.

사다리 (run_v2.LADDER 를 늘림, 엔진·비용·기간·판정 v3 그대로):
  L3  v3 기준선 그대로(재현 확인 — v3 보고서와 거래 수·CAGR·MDD 가 다르면 실적 단계를 돌리지 않는다)
  L7  = L3 + E1 (최근 분기 영업이익 YoY >= 25%, 매출 YoY > 0)
  L8  = L3 + E2 (E1 + 앞 분기도 영업이익 YoY >= 25%)
  L9  = L8 + EU (그날 시장 상태 trade 면 기준 40%)
  L10 = L6(L3+RS90) + E2
  L8n 민감도(판정 안 함): L8 에서 계산 불가 = 통과
실적 판정 시점: 신호일 t(장중 진입일)에 available_from <= t 인 값만. EU 의 '그날 시장 상태'는 장 시작 전에 아는 t-1 값(엔진의 관망 판단과 같은 날).
VKOSPI 는 규칙이 아니다: 진입일 종가를 거래에 붙이고 5분위 진단만(경계 = 2015~2020 일별 VKOSPI).
"""
from __future__ import annotations

import csv
import random
import sys
import time
from dataclasses import replace

import numpy as np
import pandas as pd

from . import data, gate
from .engine import Params, features, market_state, signals, simulate, stats
from .fundamentals import REASONS, UNCOMPUTABLE, Fundamentals
from .run import PERIODS, START, pct, sub
from .run_v2 import LADDER, row
from .run_v3 import gap_line

BASE = dict(LADDER)
L3, L6 = BASE["L3 +20일선 3일"], BASE["L6 L3+RS90"]
LADDER_V4 = [   # (이름, 엔진 kw, 실적 모드, 계산불가=통과, 판정 여부, 비교 기준 단계)
    ("L3 v3 기준선",     L3, None, False, True,  None),
    ("L7 L3+E1",         L3, "E1", False, True,  "L3 v3 기준선"),
    ("L8 L3+E2",         L3, "E2", False, True,  "L3 v3 기준선"),
    ("L9 L8+EU",         L3, "EU", False, True,  "L3 v3 기준선"),
    ("L10 L6+E2",        L6, "E2", False, True,  "L6 기준(L3+RS90)"),
    ("L8n 민감도(참고)", L3, "E2", True,  False, "L3 v3 기준선"),
]
V3_L3 = "L3 +20일선 3일"


def v3_numbers(report: str, name: str = V3_L3):
    """report_v3.txt 사다리 줄에서 (거래, CAGR, MDD) 문자열."""
    for line in report.splitlines():
        if line.startswith(name + " |"):
            p = [x.strip() for x in line.split("|")]
            return p[1], p[9], p[10]
    return None


def reproduces(mine: tuple, report: str) -> tuple[bool, str]:
    v3 = v3_numbers(report)
    if v3 is None:
        return False, "v3 보고서에서 L3 줄을 못 찾음"
    ok = tuple(mine) == tuple(v3)
    return ok, f"v4 L3 (거래, CAGR, MDD) = {tuple(mine)} / v3 보고서 = {v3} → {'같음' if ok else '다름'}"


def fin_filter(sigs, cols, days, state, fd: Fundamentals, mode, nodata_pass):
    """신호마다 판정. 반환 = (통과 신호, 판정 목록[t, j, dict])."""
    keep, info = [], []
    for i, (t, j) in enumerate(zip(sigs["t"].to_numpy(), sigs["j"].to_numpy())):
        r = fd.judge(cols[j], days[t].date(), mode, bull=(state[t - 1] == "trade"), nodata_pass=nodata_pass)
        info.append((int(t), int(j), r))
        if r["ok"]:
            keep.append(i)
    return sigs.iloc[keep], info


def vkospi_series():
    f = data.CACHE / "vkospi.csv"
    v = pd.read_csv(f, parse_dates=["date"]).set_index("date")["close"].astype(float)
    return v


def quintile_table(say, name, trades, edges):
    t = pd.DataFrame(trades)
    if t.empty:
        say(f"{name}: 거래 없음")
        return
    t["q"] = np.searchsorted(edges, t["vkospi"].to_numpy(), side="right") + 1
    t.loc[t["vkospi"].isna(), "q"] = 0
    for per, (a, b) in {"전체": ("2015-01-01", "2026-12-31"), "학습 2015~2020": PERIODS["학습 2015~2020"], "검증 2021~": ("2021-01-01", "2026-12-31")}.items():
        s = t[(t["entry"] >= pd.Timestamp(a)) & (t["entry"] <= pd.Timestamp(b))]
        cells = []
        for q in range(1, 6):
            x = s[s["q"] == q]["net"]
            lz = x[x <= 0]
            cells.append(f"Q{q} {len(x)}건 승률 {pct((x > 0).mean() if len(x) else None)} 기댓값 {pct(x.mean() if len(x) else None, 2)} 평균손실 {pct(lz.mean() if len(lz) else None, 2)}")
        miss = int((s["q"] == 0).sum())
        say(f"{name} {per}: " + " / ".join(cells) + (f" / VKOSPI 없음 {miss}건" if miss else ""))


def pit_check(say, picked, raw_rows):
    """실적 통과 거래 표본: 쓴 값의 available_from <= 진입일, 값이 dart_fin.csv 원래 줄과 같은지."""
    idx = {}
    for r in raw_rows:
        idx.setdefault((r["code"], r["period_end"][:10], r["account"], (r.get("available_from") or "")[:10]), []).append(r)
    bad = 0
    for tr in picked:
        rows = idx.get((tr["code"], tr["fin_period_end"], "op", tr["fin_available_from"]), [])
        vals = [float(r["value_3m"]) for r in rows if (r.get("value_3m") or "").strip()]
        ok_date = pd.Timestamp(tr["fin_available_from"]) <= pd.Timestamp(tr["entry"])
        ok_val = any(abs(v - tr["op_value"]) < 0.5 for v in vals)
        bad += not (ok_date and ok_val)
        say(f"  {tr['run']} {tr['code']} 진입 {pd.Timestamp(tr['entry']):%Y-%m-%d} 분기 {tr['fin_period_end']} 공개 {tr['fin_available_from']} "
            f"영업이익 {tr['op_value']:,.0f} → 날짜 {'O' if ok_date else 'X'} 원자료 {'O' if ok_val else 'X'}")
    return bad


def main(argv=None) -> int:
    t0 = time.time()
    out = []
    say = lambda *a: (print(*a), out.append(" ".join(str(x) for x in a)))  # noqa: E731
    u = data.universe()
    idx = {k: data.index(k) for k in ("KS11", "KQ11")}
    days = idx["KS11"].index
    pn = data.panel(data.candles(list(u["code"])), days)
    cols = pn["close"].columns
    mkt_of = dict(zip(u["code"], u["market"].map({"KOSPI": "KS11", "KOSDAQ": "KQ11"}).fillna("KQ11")))
    with open(data.CACHE / "dart_fin.csv", encoding="utf-8-sig", newline="") as fh:
        raw = list(csv.DictReader(fh))
    fd = Fundamentals(raw)
    vk = vkospi_series()
    say(f"[데이터] 종목 {len(cols)}, 거래일 {len(days)} ({days[0]:%Y-%m-%d}~{days[-1]:%Y-%m-%d}), dart_fin {len(raw)}줄(실적 있는 종목 {len(fd.q)}), "
        f"VKOSPI {len(vk)}일({vk.index[0]:%Y-%m-%d}~{vk.index[-1]:%Y-%m-%d})")
    say(f"[v4] 엔진·비용·기간·판정 v3 그대로. 실적 기준 영업이익 YoY {pct(0.25, 0)}(EU 강세장 {pct(0.40, 0)}), 매출 YoY>0, 최근 분기 {200}일 넘으면 stale, 계산 불가 = 탈락")

    feats = {}
    def prep(rs_min):
        if rs_min not in feats:
            p = Params(rs_min=rs_min)
            f = features(pn, p)
            ms = market_state(idx, days, p.slope_min)
            feats[rs_min] = (f, ms, signals(pn, f, mkt_of, ms, p, 1.0, START))
            say(f"[신호] RS{rs_min}: 장중 피봇 돌파 후보(K>=1.0) {len(feats[rs_min][2])}건, 종가 돌파 {int(feats[rs_min][2]['close_break'].sum())}건")
        return feats[rs_min]

    results, judged, all_trades = {}, {}, []
    base_runs = {}
    say(f"\n[1] 사다리 (시장필터 ON, 비용 후, 포지션 기준) {START}~")
    say("단계 | 거래 | 승률 | 평균이익 | 평균손실 | 손익비 | 기댓값%(비용전) | 기댓값R | 평균보유일 | CAGR | MDD | MDD기간 | 노출도 | 청산사유 | 미체결 | 실적 통과/후보")
    v3rep = (data.CACHE / "out" / "report_v3.txt")
    v3txt = v3rep.read_text(encoding="utf-8") if v3rep.exists() else ""
    for name, kw, mode, ndp, _, _ in LADDER_V4:
        f, ms, sigs = prep(kw["rs_min"])
        state = ms["state"].to_numpy()
        p = Params(use_filter=True, **kw)
        if mode:
            s2, info = fin_filter(sigs, cols, days, state, fd, mode, ndp)
            judged[name] = info
        else:
            s2 = sigs
        r, g = simulate(pn, f, s2, ms, p, START), simulate(pn, f, s2, ms, replace(p, costs=False), START)
        results[name] = r
        say(row(name, r, g) + (f" | {len(s2)}/{len(sigs)}" if mode else ""))
        if name == "L3 v3 기준선":
            s = stats(r.trades, r.equity, r.exposure)
            ok, msg = reproduces((str(s["n"]), pct(s["cagr"]), pct(s["mdd"])), v3txt)
            say(f"[재현] {msg}")
            if not ok:
                say("L3 재현이 v3 와 달라 실적 단계를 돌리지 않는다(지시서 6항). 원인부터 확인 필요.")
                break
    if "L7 L3+E1" not in results:
        _write(out, all_trades, t0)
        return 1
    # L10 비교 기준 L6(실적 없음) — [8] 막은 거래 손익용
    f6, ms6, sig6 = prep(90)
    base_runs["L6 기준(L3+RS90)"] = simulate(pn, f6, sig6, ms6, Params(use_filter=True, **L6), START)
    base_runs["L3 v3 기준선"] = results["L3 v3 기준선"]

    # 거래마다 실적·VKOSPI 열
    lookup = {nm: {(cols[j], days[t]): r for t, j, r in info} for nm, info in judged.items()}
    fd_e2 = {}
    for name, *_ in LADDER_V4:
        for tr in results[name].trades:
            key = (tr["code"], tr["entry"])
            jr = lookup.get(name, {}).get(key)
            if jr is None:   # 실적 거름 없는 단계도 E2 값을 참고로 붙인다
                if key not in fd_e2:
                    t_i = days.get_loc(tr["entry"])
                    fd_e2[key] = fd.judge(tr["code"], tr["entry"].date(), "E2", bull=(feats[70][1]["state"].iloc[t_i - 1] == "trade"))
                jr = fd_e2[key]
            v = vk.get(tr["entry"], np.nan)
            all_trades.append(dict(tr, run=name, vkospi=v, e_reason=jr["reason"], op_yoy=jr["op_yoy"], rev_yoy=jr["rev_yoy"],
                                   prev_op_yoy=jr["prev_op_yoy"], fin_period_end=jr["fin_period_end"], fin_available_from=jr["fin_available_from"],
                                   op_value=jr["op_value"]))

    say(f"\n[2] 판정 (바꾸지 않은 공통 기준: 비용·세금 뒤 기댓값>0, MDD<={pct(gate.MDD_MAX, 0)}, 거래>={gate.N_MIN}, 최근 {gate.RECENT[0]}~{gate.RECENT[1]} 기댓값>0)")
    for name, kw, mode, ndp, judge_it, _ in LADDER_V4:
        v, c = gate.verdict(results[name], False)
        say(f"{name}: 기댓값 {pct(c['exp'][0], 2)} {'O' if c['exp'][1] else 'X'}, MDD {pct(c['mdd'][0])} {'O' if c['mdd'][1] else 'X'}, "
            f"거래 {c['n'][0]} {'O' if c['n'][1] else 'X'}, 최근2년 기댓값 {pct(c['recent_exp'][0], 2)} {'O' if c['recent_exp'][1] else 'X'} → "
            + (v if judge_it else f"(참고, 판정 안 함: 기준상 {v})"))

    say("\n[3] 기간 분할 (비용 후): 거래 | 승률 | 기댓값% | 기댓값R | CAGR | MDD")
    for name, r in results.items():
        for pn_, (a, b) in {**PERIODS, "최근2년(판정)": gate.RECENT}.items():
            s = sub(r, a, b)
            say(f"{name} {pn_}: {s['n']} | {pct(s.get('win'))} | {pct(s.get('exp'), 2)} | {s.get('exp_R', 0):.3f} | {pct(s['cagr'])} | {pct(s['mdd'])}")

    # [4] 실적 계산이 되는 첫 날: RS70 후보 신호 중 E1 계산이 처음 된(계산 불가 사유가 아닌) 신호일
    first = min((days[t] for t, j, r in judged["L7 L3+E1"] if r["reason"] not in UNCOMPUTABLE), default=None)
    say(f"\n[4] 실적 계산 가능 구간만 (첫 날 = RS70 후보 신호 중 E1 계산이 처음 된 날 {first:%Y-%m-%d} ~ {days[-1]:%Y-%m-%d}, 참고용, 판정은 [2])")
    say("단계 | 거래 | 승률 | 기댓값% | 기댓값R | CAGR | MDD | 최근2년 기댓값")
    for name, r in results.items():
        s = sub(r, first, days[-1])
        rr = sub(r, *gate.RECENT)
        say(f"{name} | {s['n']} | {pct(s.get('win'))} | {pct(s.get('exp'), 2)} | {s.get('exp_R', 0):.3f} | {pct(s['cagr'])} | {pct(s['mdd'])} | {pct(rr.get('exp'), 2)}")

    say("\n[5] 실적 탈락 사유 건수 (후보 신호 기준, 연도별: " + " / ".join(REASONS) + " / 통과)")
    for name, info in judged.items():
        df = pd.DataFrame([(days[t].year, r["reason"]) for t, j, r in info], columns=["y", "why"])
        tab = df.groupby(["y", "why"]).size().unstack(fill_value=0)
        tot = df["why"].value_counts().to_dict()
        say(f"{name} 합계: " + ", ".join(f"{k} {tot.get(k, 0)}" for k in (*REASONS, "pass")))
        for y, x in tab.iterrows():
            say(f"  {y}: " + ", ".join(f"{k} {int(x.get(k, 0))}" for k in (*REASONS, "pass")))

    edges = np.quantile(vk[PERIODS["학습 2015~2020"][0]:PERIODS["학습 2015~2020"][1]].to_numpy(), [0.2, 0.4, 0.6, 0.8])
    say(f"\n[6] VKOSPI 진입일 5분위 진단 (규칙 아님). 경계 = 2015~2020 일별 종가 20/40/60/80% 값 {', '.join(f'{e:.2f}' for e in edges)}, 검증 구간도 같은 경계")
    for name in ("L3 v3 기준선", "L8 L3+E2"):
        quintile_table(say, name, [t for t in all_trades if t["run"] == name], edges)

    say("\n[7] 연도별 수익률 (비용 후)")
    for name, r in results.items():
        rows = []
        for y in range(2015, 2027):
            prev, cur = r.equity.loc[:f"{y - 1}-12-31"], r.equity.loc[str(y)]
            if cur.empty:
                continue
            rows.append(f"{y} {pct(cur.iloc[-1] / (prev.iloc[-1] if len(prev) else r.equity.iloc[0]) - 1)}")
        say(f"{name}: " + "; ".join(rows))

    say("\n[8] 실적 거름이 막은 거래가 기준 단계에서 낸 손익 (기준 단계 거래 중 같은 날 실적 판정 탈락분, 비용 후 거래당 수익률 합)")
    for name, kw, mode, ndp, _, base in LADDER_V4:
        if not mode:
            continue
        bt = base_runs[base].trades
        st = feats[kw["rs_min"]][1]["state"].to_numpy()
        blocked = [t for t in bt if not fd.judge(t["code"], t["entry"].date(), mode, bull=(st[days.get_loc(t["entry"]) - 1] == "trade"), nodata_pass=ndp)["ok"]]
        net = [t["net"] for t in blocked]
        say(f"{name} (기준 {base} {len(bt)}건): 막은 거래 {len(blocked)}건, 그중 이익 {sum(x > 0 for x in net)} / 손실 {sum(x <= 0 for x in net)}, "
            f"수익률 합 {pct(sum(net), 1)}, 거래당 {pct(np.mean(net) if net else None, 2)} / 남긴 거래 거래당 "
            f"{pct(np.mean([t['net'] for t in bt if t not in blocked]) if len(bt) > len(blocked) else None, 2)}")

    say("\n[9] 갭 하락 손절 (v3 와 같은 집계)")
    for name, r in results.items():
        say(gap_line(name, r.trades))

    say("\n[10] 포인트인타임 자기 점검: 실적 통과 거래 무작위 20건(seed 4081): 쓴 영업이익의 available_from <= 진입일, 값 = dart_fin.csv 원래 줄")
    pool = [t for t in all_trades if t["run"] in ("L7 L3+E1", "L8 L3+E2", "L9 L8+EU", "L10 L6+E2") and t["e_reason"] == "pass"]
    picked = random.Random(4081).sample(pool, min(20, len(pool)))
    bad = pit_check(say, picked, raw)
    say(f"불일치 {bad}건 / {len(picked)}건")

    say("\n주: 장중 진입은 '고가>피봇인 날 max(시가,피봇)에 체결'로 근사(분봉 없음). 실적 판정은 신호일(=장중 진입일) 기준 available_from<=그날.")
    say("주: 4분기 derived_q4 가 없으면 그 분기는 없음(no_data), 더 옛 분기로 내려가지 않는다. 흑자전환(전년 0 이하)은 통과 아님(prior_le0).")
    say("주: 연패 축소·피라미딩·3C·플랫 없음. 결과 보고 거름 숫자를 바꿔 다시 돌리지 않았다.")
    _write(out, all_trades, t0)
    return 0


def _write(out, all_trades, t0):
    out.append(f"\n실행 {time.time() - t0:.0f}초")
    print(out[-1])
    od = data.CACHE / "out"
    od.mkdir(exist_ok=True)
    (od / "report_v4.txt").write_text("\n".join(out), encoding="utf-8")
    pd.DataFrame(all_trades).to_csv(od / "trades_v4.csv", index=False)


if __name__ == "__main__":
    sys.exit(main())
