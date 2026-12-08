"""소액 실전 주문 (회장 지시 12/09, 12/11 첫 주문 예정). 연습 루프와 같은 신호(entry_check·holding_check)로 실제 주문을 넣는다.

    python3 -m bot.live.loop --live      # 스위치가 켜져 있고 상한 숫자 4개가 다 있을 때만 실전. 아니면 아무 주문 없이 끝난다

안전장치
  ① 스위치 2개 모두 켜야 주문: sb_settings live_enabled='on' (기본 'off') + 실행 인자 --live. 하나라도 아니면 주문 0
  ② 상한(sb_settings, 값 없음 = 실전 거부): live_max_order_krw 1회 주문 금액, live_max_total_krw 총 투입 금액,
     live_max_positions 동시 보유 종목 수, live_daily_loss_krw 하루 손실 한도. 수량 = min(SZ-1, 1회 상한, 남은 총 상한)
  ③ 매수 체결 즉시 손절선 = 평균 체결가 x 0.94 를 sb_positions(account='kis_bot')에 등록. 한투 API 에 국내 주식 스톱 주문이 없어
     장중 조회가가 손절선 이하면 바로 시장가 매도(EX-1). 손절선 갱신은 종가 기준 하루 1회, 위로만(close_update)
  ④ 오늘 실현 손실 ≥ 하루 손실 한도 → 그날 신규 매수 중지(매도·손절은 계속)
  ⑤ 모든 주문(체결·일부 체결·미체결·거부)을 sb_orders_log(source='bot')와 ~/.swingbot/live_orders.jsonl 에 남긴다
매수는 IOC 지정가(피봇 x 1.03 을 호가 단위로 내림 — EN-2 추격 금지 그대로), 남은 수량은 자동 취소. 매도는 시장가.
관문은 sb_buy_blockers 전부(연습에서 빼던 UV-1 종목 승인·FN-1 생활비 분리도 실전에선 그대로).
"""
from __future__ import annotations

import json
import math
import time
from datetime import date

from ..config import HOME
from .exits import close_exit
from .loop import BE_R, STOP_PCT, Book, holding_check, order_row

ACCOUNT = "kis_bot"
LIMIT_KEYS = ("live_max_order_krw", "live_max_total_krw", "live_max_positions", "live_daily_loss_krw")
LOG_FILE = HOME / "live_orders.jsonl"
FILL_WAIT_S = 1.5


def tick(price: float) -> int:
    """KRX 호가 단위(2023-01 통일)."""
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < lim:
            return t
    return 1000


def tick_floor(price: float) -> int:
    t = tick(price)
    return int(math.floor(price / t) * t)


def load_limits(db) -> tuple[bool, dict, list[str]]:
    """(스위치 on?, 상한, 빈 칸). 빈 칸이 하나라도 있으면 실전 거부."""
    rows = {r["key"]: r["value"] for r in db.select("sb_settings", "select=key,value&key=in.(live_enabled," + ",".join(LIMIT_KEYS) + ")")}
    lim, missing = {}, []
    for k in LIMIT_KEYS:
        try:
            v = float(rows.get(k) or "")
            if v <= 0:
                raise ValueError
            lim[k] = v
        except ValueError:
            missing.append(k)
    return (str(rows.get("live_enabled") or "off").lower() == "on"), lim, missing


class RealBook(Book):
    """Book 과 같은 판정, 주문만 실제로. broker = Kis(주문·체결조회), account = '12345678-01'."""
    def __init__(self, positions, sink, broker, account: str, limits: dict, loss_today: float = 0.0,
                 store=None, warn=print, today: date | None = None, sleep=time.sleep):
        super().__init__(positions, sink, store=store, warn=warn)
        self.broker, self.account, self.lim, self.loss_today = broker, account, limits, loss_today
        self.today, self.sleep = today or date.today(), sleep

    def invested(self) -> float:
        return sum(p["entry"] * p["qty"] for p in self.pos.values())

    def blockers(self) -> list[str]:
        b = []
        if self.loss_today >= self.lim["live_daily_loss_krw"]:
            b.append(f"하루 손실 한도 {self.lim['live_daily_loss_krw']:,.0f}원 도달(오늘 실현 손실 {self.loss_today:,.0f}원) → 오늘 신규 중지")
        if len(self.pos) >= self.lim["live_max_positions"]:
            b.append(f"보유 종목 수 상한 {self.lim['live_max_positions']:.0f}")
        return b

    def _log(self, ts, code, side, rule, n, qty, status, extra: dict):
        o = order_row(ts, code, side, rule, dict(n, live=dict(extra, status=status)), max(1, qty))
        o["source"] = "bot"
        if status in ("rejected", "unfilled", "error"):
            o["rule_text"] = f"[{status}] {o['rule_text']}"
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
        return o

    def _fill(self, odno) -> dict:
        self.sleep(FILL_WAIT_S)
        return self.broker.ccld(self.account, odno, self.today)

    def buy(self, ts, code, n, box_low=None):
        if (b := self.blockers()):
            self.sink(self._log(ts, code, "buy", "EN-1", n, n["qty"], "rejected", {"blockers": b}))
            return None
        px = tick_floor(n["chase_max"])
        room = self.lim["live_max_total_krw"] - self.invested()
        qty = min(n["qty"], math.floor(self.lim["live_max_order_krw"] / px), math.floor(room / px))
        if qty <= 0:
            self.sink(self._log(ts, code, "buy", "EN-1", n, n["qty"], "rejected", {"why": "1회·총 투입 상한으로 수량 0", "limit_px": px}))
            return None
        try:
            r = self.broker.order_cash(self.account, "buy", code, qty, px, "11")
            f = self._fill(r["odno"])
        except Exception as e:
            self.warn(f"{code} 매수 주문 실패: {e}")
            self.sink(self._log(ts, code, "buy", "EN-1", n, qty, "error", {"error": str(e), "limit_px": px}))
            return None
        live = {"odno": r["odno"], "ordered": qty, "limit_px": px, "filled": f["qty"], "avg": f["avg"]}
        if f["qty"] <= 0:
            self.sink(self._log(ts, code, "buy", "EN-1", n, qty, "unfilled", live))
            return None
        stop = round(f["avg"] * (1 - STOP_PCT), 2)                 # ③ 체결가 기준 손절선 즉시 등록
        n = dict(n, price=f["avg"], qty=f["qty"], stop=stop, planned_qty=n["qty"])
        self.pos[code] = {"entry": f["avg"], "qty": f["qty"], "stop": stop, "initial_stop": stop, "be": False, "opened": ts,
                          "box_low": box_low, "exit": None, "stop_day": None}
        self._db("open", code, self.pos[code])
        o = self._log(ts, code, "buy", "EN-1", n, f["qty"], "filled" if f["qty"] == qty else "partial", live)
        o["planned_qty"], o["position_id"] = n["planned_qty"], self.pos[code].get("id")
        self.sink(o)
        return code

    def sell(self, ts, code, rule, n) -> str | None:
        p = self.pos[code]
        try:
            r = self.broker.order_cash(self.account, "sell", code, p["qty"], 0, "01")
            f = self._fill(r["odno"])
        except Exception as e:
            self.warn(f"{code} 매도 주문 실패({rule}): {e} → 다음 조회에 다시")
            self.sink(self._log(ts, code, "sell", rule, n, p["qty"], "error", {"error": str(e)}))
            return None
        live = {"odno": r["odno"], "ordered": p["qty"], "filled": f["qty"], "avg": f["avg"]}
        if f["qty"] <= 0:
            self.sink(self._log(ts, code, "sell", rule, n, p["qty"], "unfilled", live))
            return None
        px = f["avg"]
        o = self._log(ts, code, "sell", rule, dict(n, price=px), f["qty"], "filled" if f["qty"] == p["qty"] else "partial", live)
        o["position_id"] = p.get("id")
        self.sink(o)
        pnl = f["qty"] * (px - p["entry"])
        self.loss_today += max(0.0, -pnl)
        if f["qty"] < p["qty"]:                                    # 일부만 팔림 → 남은 수량은 다음 조회에 다시
            p["qty"] -= f["qty"]
            self._db("update", code, p)
            return rule
        self.pos.pop(code)
        self._db("close", code, p, rule, px, ts)
        return rule

    def on_price(self, ts, code, price, hhmm) -> str | None:
        """실전: 장중엔 손절(EX-1)과 퇴출 표시(EX-5·UV-3)만. 손절선 올리기는 종가 1일 1회(close_update)."""
        p = self.pos[code]
        r = holding_check(p, price, hhmm)
        if r and r[0] == "EX-1":
            return self.sell(ts, code, "EX-1", r[1])
        if p.get("exit"):
            n = {"price": price, "entry": p["entry"], "stop": p["stop"], "initial_stop": p["initial_stop"], "time": hhmm,
                 "exit": p["exit"], "why": p["exit"].get("why")}
            return self.sell(ts, code, p["exit"]["rule"], n)
        return None


def close_update(p: dict, bars: list[dict]) -> dict:
    """종가 1일 1회: 종가 ≥ 진입가 + 3R 이면 손절선을 진입가로(위로만). 종가 퇴출(EX-5) 표시도 같이. 바뀐 것만 돌려준다."""
    if not bars:
        return {}
    day, close, ch = bars[-1]["date"], float(bars[-1]["close"]), {}
    if p.get("stop_day") == day:
        return {}
    ch["stop_day"] = day
    if not p.get("be") and close >= p["entry"] + BE_R * (p["entry"] - p["initial_stop"]):
        new = max(p["stop"], p["entry"])                           # 위로만
        if new > p["stop"]:
            ch.update(stop=new, be=True)
    if not p.get("exit") and (x := close_exit(p, bars)):
        ch["exit"] = x
    return ch


def mark_close_live(db, log=print) -> int:
    """bot.daily: 실전 보유(account='kis_bot') 종가 처리. 반환 = 손절선 올린 종목 수."""
    from .exits import Store
    st, up = Store(db, log, ACCOUNT), 0
    for code, p in st.load_open().items():
        bars = db.select("sb_candles", f"select=date,close&code=eq.{code}&source=neq.seed&order=date.desc&limit=40")[::-1]
        ch = close_update(p, bars)
        if not ch:
            continue
        if "stop" in ch:
            up += 1
            log(f"{code} 실전 손절선 {p['stop']:,.0f} → {ch['stop']:,.0f} (종가 {bars[-1]['close']}, +3R 본전)")
        p.update(ch)
        st.update(code, p)
    return up
