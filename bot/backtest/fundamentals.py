"""DART 포인트인타임 실적 거름(v4, 지시서 swingbot_backtest_v4_spec_2026-12-23). 표준 라이브러리만. 조회만, 주문 없음.

원자료 ~/.swingbot_bt/dart_fin.csv (레포에 올리지 않는다). 날짜 d 에 '알 수 있던 값'만 쓴다:
- available_from <= d 인 줄만. available_from 이 빈 줄은 버린다. comparative(다음 해 보고서의 전기 비교값) 줄은 value_3m 이 없어 쓰지 않는다.
- 같은 (code, period_end, account) 에 여러 줄이면 available_from <= d 중 가장 늦은 접수본(value_3m 있는 줄).
- 분기 3개월 값 = value_3m. 4분기는 value_origin=derived_q4 줄. 없으면 그 분기는 없음(여기서 새로 계산하지 않는다).
- '최근 분기' = d 에 알 수 있던 영업이익 줄(누적만 있는 4분기 줄 포함) 중 period_end 가 가장 늦은 분기.
  그 분기에 3개월 값이 없으면(4분기 derived_q4 없음) no_data — 더 옛 분기로 내려가지 않는다(보수적).
- 전년 같은 분기 = period_end 의 (연-1, 같은 달). 앞 분기 = (같은 연, 달-3). 결산월이 12월이 아니어도 같은 규칙.
판정 E1 / E2 / EU 와 탈락 사유(no_data / fs_div_mismatch / prior_le0 / stale / below)는 judge() 하나에서.
"""
from __future__ import annotations

import csv
from bisect import bisect_right
from datetime import date
from pathlib import Path

REASONS = ("no_data", "fs_div_mismatch", "prior_le0", "stale", "below")
UNCOMPUTABLE = ("no_data", "fs_div_mismatch", "prior_le0", "stale")
OP_MIN, OP_MIN_BULL, STALE_DAYS = 0.25, 0.40, 200


def _d(s) -> date:
    return s if isinstance(s, date) else date.fromisoformat(str(s)[:10])


def _ym(y: int, m: int) -> tuple[int, int]:
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return y, m


class Fundamentals:
    """rows: dart_fin.csv 와 같은 열 이름의 dict 들. 코드별·계정별·(연, 월)별로 접수일 순 목록을 만든다."""

    def __init__(self, rows):
        self.q: dict[str, dict[str, dict[tuple[int, int], list]]] = {}
        for r in rows:
            af = (r.get("available_from") or "").strip()
            if not af or r.get("value_origin") not in ("reported", "derived_q4"):
                continue
            pe = _d(r["period_end"])
            v3 = (r.get("value_3m") or "").strip()
            rec = (_d(af), float(v3) if v3 else None, r.get("fs_div", ""), r["period_end"][:10], af[:10], r.get("rcept_no", ""))
            self.q.setdefault(r["code"], {}).setdefault(r["account"], {}).setdefault((pe.year, pe.month), []).append(rec)
        for accts in self.q.values():
            for per in accts.values():
                for k in per:
                    per[k].sort(key=lambda x: (x[0], x[1] is not None))
        self.af = {c: {a: {k: [x[0] for x in v] for k, v in per.items()} for a, per in accts.items()} for c, accts in self.q.items()}

    @classmethod
    def load(cls, path) -> "Fundamentals":
        with open(Path(path), encoding="utf-8-sig", newline="") as fh:
            return cls(csv.DictReader(fh))

    def _known(self, code, acct, ym, d):
        """d 에 보이던 줄들 중 가장 늦은 접수본(3개월 값 있는 줄). 없으면 None."""
        per = self.q.get(code, {}).get(acct, {})
        if ym not in per:
            return None
        lst = per[ym][: bisect_right(self.af[code][acct][ym], d)]
        withv = [x for x in lst if x[1] is not None]
        return withv[-1] if withv else None

    def latest_period(self, code, d):
        per, afs = self.q.get(code, {}).get("op", {}), self.af.get(code, {}).get("op", {})
        seen = [k for k in per if afs[k][0] <= d]
        return max(seen) if seen else None

    def _yoy(self, code, acct, ym, d):
        """(값 또는 None, 사유 또는 None, 현재 줄)."""
        cur, pri = self._known(code, acct, ym, d), self._known(code, acct, _ym(ym[0] - 1, ym[1]), d)
        if cur is None or pri is None:
            return None, "no_data", cur
        if cur[2] != pri[2]:
            return None, "fs_div_mismatch", cur
        if pri[1] <= 0:
            return None, "prior_le0", cur
        return cur[1] / pri[1] - 1, None, cur

    def judge(self, code: str, d, mode: str = "E1", bull: bool = False, nodata_pass: bool = False) -> dict:
        """mode E1 | E2 | EU. bull = 그날 엔진 market_state 가 'trade'(EU 에서만 40%). nodata_pass = 계산 불가를 통과로(민감도 L8n 전용)."""
        d = _d(d)
        th = OP_MIN_BULL if (mode == "EU" and bull) else OP_MIN
        out = {"ok": False, "reason": None, "op_yoy": None, "rev_yoy": None, "prev_op_yoy": None,
               "fin_period_end": None, "fin_available_from": None, "op_value": None, "th": th}
        ym = self.latest_period(code, d)

        def fail(why):
            if nodata_pass and why in UNCOMPUTABLE:
                return False
            out["reason"] = why
            return True

        if ym is None:
            if fail("no_data"):
                return out
        else:
            last = self.q[code]["op"][ym][0][3]
            out["fin_period_end"] = last
            if (d - _d(last)).days > STALE_DAYS:
                if fail("stale"):
                    return out
            else:
                op, why, cur = self._yoy(code, "op", ym, d)
                if cur is not None:
                    out["fin_available_from"], out["op_value"] = cur[4], cur[1]
                out["op_yoy"] = op
                if why and fail(why):
                    return out
                if op is not None and op < th:
                    out["reason"] = "below"
                    return out
                rev, why, _ = self._yoy(code, "rev", ym, d)
                out["rev_yoy"] = rev
                if why and fail(why):
                    return out
                if rev is not None and not rev > 0:
                    out["reason"] = "below"
                    return out
                if mode in ("E2", "EU"):
                    pv, why, _ = self._yoy(code, "op", _ym(ym[0], ym[1] - 3), d)
                    out["prev_op_yoy"] = pv
                    if why and fail(why):
                        return out
                    if pv is not None and pv < th:
                        out["reason"] = "below"
                        return out
        out["ok"] = True
        out["reason"] = "pass"
        return out
