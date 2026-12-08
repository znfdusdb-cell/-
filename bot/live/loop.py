"""연습 모드 장중 루프 (팀장 지시서 2026-11-05 일감 A). 기본은 주문서를 '기록'만 한다. --live 는 bot.live.real(소액 실전, 스위치 기본 꺼짐).

    python3 -m bot.live.loop                                   # 오늘 09:00~15:30 KST 현재가 폴링 → sb_orders_log(source='practice')
    python3 -m bot.live.loop --replay 2026-05-01..2026-10-31   # 일봉 근사 재생 → ~/.swingbot/replay_orders.jsonl → audit

판정(확정본 규칙 번호를 주문서 rule_id·note 에 남긴다):
  EN-1 체결가 > 피봇 AND 11:00 기준 누적 거래량 ≥ 50일 평균 일거래량 x 0.5
  EN-2 체결가 ≤ 피봇 x 1.03 (추격 금지)
  sb_can_buy(code, price) = true (UV-1·UV-5·FN-1·CD-1·MF-1·EN-7, DB 관문)
  SZ-1 수량 = 잔고 x 1.25% ÷ (체결가 x 6%) 내림, RR-1 손익비 2:1 미만이면 기록 안 함
  EX-1 보유 종목 체결가 ≤ 손절선 → 매도 주문서(장중 즉시), EX-3 +3R(손절폭 x3) 도달 → 손절선을 매수가로 올린 기록
  EX-5 bot.daily 가 종가로 표시한 '다음 장 시작 매도'(20일선 아래 종가 3일 연속·박스 하단 종가 이탈) → 09:00 이후 첫 조회가 매도
  UV-3 sb_stocks.stage='exited'(퇴출 승인) 종목의 연습 보유 → 첫 조회가 매도. 우선순위 EX-1 > EX-5·UV-3 > EX-3 (bot.live.exits)
연습 보유는 sb_positions(account='practice')에 기록, practice_positions.json 은 캐시. 2R 절반 익절은 연습에 넣지 않는다(지시서 11/27 D).
웹소켓(H0STCNT0)은 표준 라이브러리에 없어 쓰지 않는다. 폴링만, 호출 간격은 kis.MIN_INTERVAL(초당 약 12건).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import date, datetime, timedelta, timezone

from ..config import HOME

KST = timezone(timedelta(hours=9))
CHASE = 0.03          # EN-2
VOL_FRAC = 0.5        # EN-1
VOL_CUTOFF = "11:00"  # EN-1 개장 2시간
RISK_PCT = 0.0125     # SZ-1 (지시서 숫자)
STOP_PCT = 0.06       # EX-1
BE_R = 3.0            # EX-3 손절폭 x3 오르면 본전(미너비니 13장 정정). 백테스트 Params.be_r 와 같은 숫자
TARGET_R = 2.0        # RR-1 목표가 = 진입가 + 2R
RR_MIN = 2.0          # RR-1
MAX_WATCH = 40        # KIS 실시간 등록 한도
PRACTICE_SKIP = ("UV-1", "FN-1")  # 연습에서만 빼는 관문(실전 sb_can_buy 는 그대로)
PRACTICE_CAPITAL = 1e8  # 연습 가상 잔고(잔고 스냅샷 없을 때). 재생 --capital 기본값과 같다
OPEN, CLOSE, POLL_S = "09:00", "15:30", 5.0
POS_FILE = HOME / "practice_positions.json"
EVENTS_FILE = HOME / "practice_events.jsonl"
ALERT_FILE = HOME / "live.alert"
REPLAY_FILE = HOME / "replay_orders.jsonl"
RULE_TEXT = {"EN-1": "피봇 장중 돌파 + 거래량", "EX-1": "손절 -6% 장중 발동",
             "EX-5": "종가 퇴출 다음 장 시작 매도", "UV-3": "퇴출 승인 → 봇 매도"}


def size(balance: float, price: float) -> int:
    """SZ-1: 거래 리스크 1.25%, 손절폭 6%. 잔고를 넘지 않게."""
    if balance <= 0 or price <= 0:
        return 0
    return max(0, min(math.floor(balance * RISK_PCT / (price * STOP_PCT)), math.floor(balance / price)))


def entry_check(w: dict, price: float, vol_ref: int, hhmm: str, balance: float, gate=None, trigger=None) -> tuple[str, str, dict]:
    """('order'|'wait'|'skip', 규칙·사유, 근거 숫자). wait = 오늘 다시 본다, skip = 오늘 끝.
    trigger = 피봇을 넘었는지 보는 가격(장중은 체결가 그대로, 재생은 일봉 고가 — 체결은 max(시가, 피봇))."""
    pv, v50 = float(w["pivot"]), float(w["vol50"] or 0)
    trigger = price if trigger is None else trigger
    n = {"price": price, "trigger": trigger, "pivot": pv, "chase_max": round(pv * (1 + CHASE), 2), "vol50": v50, "vol_ref": vol_ref,
         "vol_need": round(v50 * VOL_FRAC), "vol_cutoff": VOL_CUTOFF, "time": hhmm, "balance": balance}
    if trigger <= pv or price < pv:
        return "wait", "EN-1 피봇 미돌파", n
    if price > pv * (1 + CHASE):
        return "wait", "EN-2 추격 금지 (피봇 x 1.03 초과)", n
    if v50 <= 0 or vol_ref < v50 * VOL_FRAC:
        return ("wait" if hhmm < VOL_CUTOFF else "skip"), f"EN-1 거래량 {'대기' if hhmm < VOL_CUTOFF else '미달'} ({VOL_CUTOFF} 기준)", n
    n["blockers"] = list(gate(w["code"], price)) if gate else []
    if n["blockers"]:
        return "skip", "sb_can_buy=false: " + "; ".join(n["blockers"]), n
    stop, target = round(price * (1 - STOP_PCT), 2), round(price * (1 + TARGET_R * STOP_PCT), 2)
    n.update(stop=stop, target=target, rr=round((target - price) / (price - stop), 3), qty=size(balance, price))
    if n["rr"] < RR_MIN:
        return "skip", f"RR-1 손익비 {n['rr']} < {RR_MIN}", n
    if n["qty"] <= 0:
        return "skip", "SZ-1 수량 0 (잔고 부족)", n
    return "order", "EN-1", n


def holding_check(p: dict, price: float, hhmm: str) -> tuple[str, dict] | None:
    """보유 종목: EX-1 손절(우선) → EX-3 +3R(BE_R) 본전. 결과 없으면 None."""
    n = {"price": price, "entry": p["entry"], "stop": p["stop"], "initial_stop": p["initial_stop"], "time": hhmm}
    if price <= p["stop"]:
        return "EX-1", n
    if not p.get("be") and price >= p["entry"] + BE_R * (p["entry"] - p["initial_stop"]):
        return "EX-3", n
    return None


def order_row(ts: str, code: str, side: str, rule: str, n: dict, qty: int) -> dict:
    return {"ts": ts, "code": code, "side": side, "qty": qty, "planned_qty": qty, "price": n["price"], "source": "practice",
            "rule_id": rule, "rule_text": RULE_TEXT[rule], "is_violation": False, "stop_price": n.get("stop"),
            "target_price": n.get("target"), "account_balance_at": n.get("balance"), "note": json.dumps(n, ensure_ascii=False)}


class Book:
    """연습 보유 장부. 주문서는 sink 로, 손절선 이동(EX-3)·판정 기록은 events 로, 포지션은 store(sb_positions)로."""
    def __init__(self, positions: dict, sink, events=None, store=None, warn=print):
        self.pos, self.sink, self.events = positions, sink, events if events is not None else []
        self.store, self.warn = store, warn

    def _db(self, fn, *a):
        if self.store:
            try:
                getattr(self.store, fn)(*a)
            except Exception as e:   # DB 가 안 돼도 주문서·캐시는 계속(다음 시작 때 DB 와 맞춘다)
                self.warn(f"sb_positions {fn} 실패 {a[0]}: {e}")

    def buy(self, ts, code, n, box_low=None):
        o = order_row(ts, code, "buy", "EN-1", n, n["qty"])
        self.pos[code] = {"entry": n["price"], "qty": n["qty"], "stop": n["stop"], "initial_stop": n["stop"], "be": False, "opened": ts,
                          "box_low": box_low, "exit": None}
        self._db("open", code, self.pos[code])
        o["position_id"] = self.pos[code].get("id")
        self.sink(o)

    def sell(self, ts, code, rule, n) -> str:
        p = self.pos.pop(code)
        o = order_row(ts, code, "sell", rule, n, p["qty"])
        o["position_id"] = p.get("id")
        self.sink(o)
        self._db("close", code, p, rule, n["price"], ts)
        return rule

    def mark_exit(self, code, x: dict) -> None:
        """다음 조회가에 팔 표시(EX-5 종가 퇴출·UV-3 퇴출 승인). 이미 표시가 있으면 먼저 것을 둔다."""
        if code in self.pos and not self.pos[code].get("exit"):
            self.pos[code]["exit"] = x
            self._db("update", code, self.pos[code])

    def on_price(self, ts, code, price, hhmm) -> str | None:
        p = self.pos[code]
        r = holding_check(p, price, hhmm)
        if r and r[0] == "EX-1":                                    # EX-4 우선순위: 손절이 먼저
            return self.sell(ts, code, "EX-1", r[1])
        if p.get("exit"):
            x = p["exit"]
            n = {"price": price, "entry": p["entry"], "stop": p["stop"], "initial_stop": p["initial_stop"], "time": hhmm,
                 "exit": x, "why": x.get("why")}
            return self.sell(ts, code, x["rule"], n)
        if not r:
            return None
        rule, n = r
        p.update(stop=p["entry"], be=True)
        self._db("update", code, p)
        self.events.append({"ts": ts, "code": code, "rule": "EX-3", "stop_from": n["stop"], "stop_to": n["entry"], **n})
        return rule


# ---------------------------------------------------------------- 재생 (일봉 근사)
def replay(candles: dict[str, list[dict]], d0: str, d1: str, capital: float) -> tuple[list[dict], list[dict], dict]:
    """과거 일봉으로 근사 재생. 고가 > 피봇이면 max(시가, 피봇) 체결, 거래량은 그날 전체(11:00 누적 대신), sb_can_buy 미적용.
    감시 목록은 전날까지 일봉으로 setups.compute 가 2단계+피봇을 낸 종목."""
    from ..setups import compute
    from .exits import close_exit
    orders, cash = [], [capital]

    def sink(o):
        cash[0] += (-1 if o["side"] == "buy" else 1) * o["qty"] * o["price"]
        orders.append(o)
    book = Book({}, sink)
    stat = {"days": 0, "signals": 0, "skips": {}}
    days = sorted({c["date"] for cs in candles.values() for c in cs if d0 <= c["date"] <= d1})
    idx = {k: {c["date"]: i for i, c in enumerate(cs)} for k, cs in candles.items()}
    for d in days:
        stat["days"] += 1
        for code, cs in candles.items():
            i = idx[code].get(d)
            if i is None or i < 60:
                continue
            bar, ts = cs[i], f"{d}T15:30:00+09:00"
            if code in book.pos:
                for k in ("open", "low", "high"):     # 시가(갭이면 시가 체결, 전날 종가 퇴출 표시는 시가 매도) → 저가(손절 우선) → 고가(+3R)
                    if code in book.pos:
                        px = book.pos[code]["stop"] if k == "low" and bar["low"] <= book.pos[code]["stop"] else bar[k]
                        book.on_price(f"{d}T09:00:00+09:00" if k == "open" else ts, code, px, "근사")
                if code in book.pos and (x := close_exit(book.pos[code], cs[max(0, i - 40):i + 1])):
                    book.mark_exit(code, x)                       # 오늘 종가 → 다음 날 시가 매도(EX-5)
                continue
            hist = [dict(c) for c in cs[max(0, i - 400):i]]
            s = compute(code, hist)
            if not s or not s["pivot"] or bar["high"] <= s["pivot"]:
                continue
            stat["signals"] += 1
            w = {"code": code, "pivot": s["pivot"], "vol50": sum(c["volume"] for c in cs[i - 50:i]) / 50}
            fill = max(bar["open"], s["pivot"])
            eq = cash[0] + sum(p["qty"] * bar["close"] for p in book.pos.values())
            v, why, n = entry_check(w, fill, bar["volume"], VOL_CUTOFF, eq, trigger=bar["high"])
            if v == "order" and n["qty"] * fill > cash[0]:
                v, why = "skip", "현금 부족"
            if v == "order":
                n["approx"] = "재생 근사: 일봉 고가>피봇 → max(시가,피봇) 체결, 거래량=하루 전체, sb_can_buy 미적용"
                book.buy(ts, code, n, s.get("cbox_low"))
                if bar["low"] <= book.pos[code]["stop"]:               # 진입일 손절(보수적)
                    book.on_price(ts, code, book.pos[code]["stop"], "근사")
                if code in book.pos and (x := close_exit(book.pos[code], cs[max(0, i - 40):i + 1])):
                    book.mark_exit(code, x)
            else:
                stat["skips"][why.split(" (")[0]] = stat["skips"].get(why.split(" (")[0], 0) + 1
    stat["open_positions"] = len(book.pos)
    return orders, book.events, stat


# ---------------------------------------------------------------- 장중
def now_kst() -> datetime:
    return datetime.now(KST)


def alert(msg: str) -> None:
    line = f"{now_kst():%Y-%m-%d %H:%M} 연습 루프: {msg}"
    print("ALERT", line, file=sys.stderr)
    with open(ALERT_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_watchlist(db, today: date) -> list[dict]:
    q = f"&as_of=lt.{today}&order=as_of.desc&limit={MAX_WATCH}"
    try:
        rows = db.select("sb_watchlist", "select=as_of,code,pivot,stop,vol50,reason,box_low" + q)
    except RuntimeError:     # 11/27 마이그레이션(box_low) 적용 전
        rows = db.select("sb_watchlist", "select=as_of,code,pivot,stop,vol50,reason" + q)
    return [r for r in rows if r["as_of"] == rows[0]["as_of"] and r["pivot"]] if rows else []


def balance_of(db) -> float:
    r = db.select("sb_balance_snapshots", "select=total_value,cash&account=eq.kis_bot&code=is.null&order=as_of.desc&limit=1")
    return float((r[0].get("total_value") or r[0].get("cash") or 0)) if r else 0.0


def run_live(live: bool = False) -> int:
    """live=True: 소액 실전(bot.live.real). 스위치·상한·계좌·잔고 중 하나라도 없으면 주문 없이 끝난다."""
    from ..config import load_env
    from ..kis import Kis, KisError
    from ..supa import Supa
    env = load_env()
    kis, db = Kis(env["KIS_APP_KEY"], env["KIS_APP_SECRET"]), Supa(env["SUPABASE_URL"], env["SUPABASE_SERVICE_KEY"])
    today = now_kst().date()
    if today.weekday() >= 5 or db.select("sb_holidays", f"select=day&day=eq.{today}"):
        print(f"{today} 휴장, 종료")
        return 0
    wl = {w["code"]: w for w in load_watchlist(db, today)}
    balance = balance_of(db)
    virtual = not balance
    if live:
        from . import real as R
        on, lim, missing = R.load_limits(db)
        why = [w for w, bad in (("sb_settings live_enabled 가 'on' 아님", not on), (f"상한 빈 칸 {missing}", missing),
                                ("~/.swingbot/env KIS_ACCOUNT(12345678-01) 없음", "-" not in env.get("KIS_ACCOUNT", "")),
                                ("봇 계좌 잔고 스냅샷 없음", virtual)) if bad]
        if why:
            print("실전 꺼짐 → 주문 없이 종료: " + "; ".join(why))
            return 0
    if virtual:
        balance = PRACTICE_CAPITAL   # 봇 계좌 잔고 스냅샷이 없으면 연습용 가상 잔고(재생·백테스트와 같은 1억). 주문서 note.balance 에 그대로 남는다
    from . import exits as X
    pos_file = HOME / "live_positions.json" if live else POS_FILE      # 실전·연습 캐시를 섞지 않는다
    cache = json.loads(pos_file.read_text(encoding="utf-8")) if pos_file.exists() else {}
    store = X.Store(db, account=R.ACCOUNT) if live else X.Store(db)
    try:
        positions = X.sync(cache, store.load_open())          # DB 우선
    except Exception as e:                                     # 11/27 마이그레이션(account practice) 적용 전 등
        alert(f"sb_positions 연습 포지션 읽기 실패 → 캐시로 진행: {e}")
        positions, store = cache, None

    def save():
        pos_file.write_text(json.dumps(positions, ensure_ascii=False), encoding="utf-8")

    def sink(o):
        if o.get("position_id") is None:
            o.pop("position_id", None)
        db.insert("sb_orders_log", [o])
        print("주문서", o["side"], o["code"], o["qty"], o["price"], o["rule_id"], json.loads(o["note"]).get("why") or "")
    if live:
        lost = db.select("sb_positions", f"select=realized_pnl&account=eq.{R.ACCOUNT}&closed_at=gte.{today}T00:00:00%2B09:00")
        book = R.RealBook(positions, sink, kis, env["KIS_ACCOUNT"], lim, sum(max(0.0, -float(r["realized_pnl"] or 0)) for r in lost),
                          store=store, warn=alert, today=today)
        print(f"실전 켜짐: 상한 {lim}, 오늘 실현 손실 {book.loss_today:,.0f}원")
    else:
        book = Book(positions, sink, store=store, warn=alert)
    try:                                                       # C. 퇴출 승인(stage='exited') → 첫 조회가 UV-3 매도
        for code, at in X.exited_approvals(db, list(positions)).items():
            book.mark_exit(code, X.uv3_mark(at))
            print(f"{code} 퇴출 승인({at}) → 첫 조회가 UV-3 매도")
    except Exception as e:
        alert(f"퇴출 승인 읽기 실패: {e}")
    save()
    codes = (list(positions) + [c for c in wl if c not in positions])[:MAX_WATCH]
    print(f"===== {now_kst():%Y-%m-%d %H:%M} 연습 루프: 감시 {len(wl)} + 연습 보유 {len(positions)}, 잔고 {balance:,.0f} =====")
    if virtual:
        print(f"SZ-1: 봇 계좌 잔고 스냅샷 없음 → 연습 가상 잔고 {PRACTICE_CAPITAL:,.0f}원으로 수량 계산")
    vol_pre, done, last_why, fails = {}, set(), {}, 0
    while (hhmm := f"{now_kst():%H:%M}") < CLOSE:
        if hhmm < OPEN:
            time.sleep(10)
            continue
        for code in codes:
            try:
                q = kis.price(code)
            except (KisError, OSError) as e:
                fails += 1
                print(f"{code} 현재가 실패: {e}")
                if fails in (20, 200):
                    alert(f"현재가 조회 실패 {fails}회 (마지막 {code}: {e})")
                continue
            if q["price"] <= 0:
                continue
            ts, hhmm = now_kst().isoformat(timespec="seconds"), f"{now_kst():%H:%M}"
            if code in positions:
                if (rule := book.on_price(ts, code, q["price"], hhmm)):
                    print(f"{code} {rule}", json.dumps(book.events[-1] if rule == "EX-3" else {}, ensure_ascii=False))
                    if rule == "EX-3":
                        with open(EVENTS_FILE, "a", encoding="utf-8") as f:
                            f.write(json.dumps(book.events[-1], ensure_ascii=False) + "\n")
                    save()
                continue
            if code not in wl or code in done or not balance:
                continue
            if hhmm < VOL_CUTOFF:
                vol_pre[code] = q["volume"]       # 11:00 기준 = 11:00 전 마지막 조회값(보수적)
            ref = q["volume"] if hhmm < VOL_CUTOFF else vol_pre.get(code, 0)

            def gate(c, p):
                # 연습 범위는 레이더·검토 종목까지(회장 결정 11/18). 돈의 성격·종목 승인 관문(UV-1 단계, FN-1 생활비 분리)은
                # 실제 돈이 나갈 때만 의미가 있어 연습에서 뺀다. 행동 규칙 관문(UV-5, CD-1, MF-1, EN-7)은 실전과 같다.
                bl = db.rpc("sb_buy_blockers", {"p_code": c, "p_price": p}) or []
                return list(bl) if live else [b for b in bl if not str(b).startswith(PRACTICE_SKIP)]   # 실전은 관문 전부
            v, why, n = entry_check(wl[code], q["price"], ref, hhmm, balance, gate)
            if v == "order":
                book.buy(ts, code, n, wl[code].get("box_low"))
                save()
                done.add(code)                  # 실전도 종목당 하루 한 번만 시도(미체결·거부여도 다시 사지 않는다)
            elif v == "skip" or why != last_why.get(code):
                print(f"{hhmm} {code} {why} {json.dumps(n, ensure_ascii=False)}")
                last_why[code] = why
                if v == "skip":
                    done.add(code)
        time.sleep(POLL_S)
    print(f"===== {now_kst():%H:%M} 종료: 연습 보유 {len(positions)}, 조회 실패 {fails} =====")
    return 0


def load_replay_candles(all_codes: bool) -> dict[str, list[dict]]:
    """VPS 캐시(cache.db) 일봉. 기본은 sb_stocks 유니버스·보유 종목, --all 이면 캐시 전 종목."""
    from ..cache import db as cdb, get_candles
    con = cdb()
    if all_codes:
        codes = [r[0] for r in con.execute("select distinct code from candles")]
    else:
        from ..config import load_env
        from ..supa import Supa
        env = load_env()
        codes = [s["code"] for s in Supa(env["SUPABASE_URL"], env["SUPABASE_SERVICE_KEY"]).select(
            "sb_stocks", "select=code&stage=in.(universe,holding)&is_seed=eq.false")]
    return {c: get_candles(con, c, 1000) for c in codes}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", help="YYYY-MM-DD..YYYY-MM-DD")
    ap.add_argument("--capital", type=float, default=1e8, help="재생 시작 잔고 (백테스트 Params.capital 과 같은 1억)")
    ap.add_argument("--all", action="store_true", help="재생: 캐시 전 종목")
    ap.add_argument("--live", action="store_true", help="소액 실전(sb_settings live_enabled='on' + 상한 4개 + KIS_ACCOUNT 가 있어야 주문)")
    a = ap.parse_args(argv)
    if not a.replay:
        try:
            return run_live(a.live)
        except Exception as e:
            alert(f"중단: {e}")
            raise
    d0, d1 = a.replay.split("..")
    orders, events, stat = replay(load_replay_candles(a.all), d0, d1, a.capital)
    with open(REPLAY_FILE, "w", encoding="utf-8") as f:
        for o in orders:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    print(f"재생 {d0}..{d1} (근사: 일봉 고가>피봇 → max(시가,피봇) 체결, 거래량=하루 전체, sb_can_buy 미적용)")
    print(f"거래일 {stat['days']}, 돌파 신호 {stat['signals']}, 주문서 {len(orders)} (매수 {sum(o['side'] == 'buy' for o in orders)}), "
          f"EX-3 {len(events)}, 미진입 {stat['skips']}, 남은 보유 {stat['open_positions']} → {REPLAY_FILE}")
    sells = {}
    for o in orders:
        if o["side"] == "sell":
            why = (json.loads(o["note"]).get("why") or "") if o["rule_id"] == "EX-5" else ""
            k = o["rule_id"] + (" 20일선" if "20일선" in why else "") + (" 박스" if "박스" in why else "")
            sells[k] = sells.get(k, 0) + 1
    print(f"매도 규칙별 {sells}")
    from .audit import check, report
    bad = sum(len(check(o)) for o in orders)
    print(f"전체 주문서 {len(orders)}장 위반 {bad}건 (아래 표는 마지막 30장)")
    return report(orders[-30:])


if __name__ == "__main__":
    sys.exit(main())
