"""과거 자료 수집: VKOSPI 일별 + DART 분기 실적(포인트인타임). 조회·저장만, 주문 없음. 표준 라이브러리만.

    python3 -m bot.history            # 이어서 수집 (bot.daily 맨 뒤에서도 돈다)
    python3 -m bot.history --status   # 요약만 (네트워크·키 안 씀)

규격: research swingbot_directive_2026-12-01 3장. 출력은 ~/.swingbot/bt/ 에만.
공식 문서 (2026-12-02 확인)
- 한투 예제 github.com/koreainvestment/open-trading-api examples_llm/domestic_stock/inquire_daily_indexchartprice
  (FHKUP03500100, 시장구분 U). 1회 건수는 예제에 없음(포털 검색 요약으로는 50건) → 달력 70일(평일 50일)씩 나눈다.
- DART opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019017 (다중회사 주요계정): 2015년부터, 최대 100개사,
  thstrm_add_amount=당기누적금액. thstrm_amount 가 3개월이라는 글은 이 문서에 없고 자매 API(apiId=2019020)에만 있다
  → '1분기+2분기=반기 누적'이 맞는 비율을 --status 에 찍는다. frmtrm_amount 는 설명이 없어 2014 분기 비교값은 누적만 쓴다.
- 한도: 오류 020 설명 '일반적으로는 20,000건 이상'(하루 기준인지는 안 적혀 있음). 공시검색 list.json = DS001&apiId=2019001.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import time
import zipfile
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import dart, master
from .config import HOME, load_env
from .kis import Kis, KisError

BT = HOME / "bt"
START = date(2015, 1, 1)
VKOSPI, KOSPI = "0503", "0001"     # 0503 은 업종코드 파일 '00503VKOSPI' 에서 (이름이 다르면 저장 안 함)
PAGE_DAYS = 70
DART_DAILY_CAP = 3000              # 하루 DART 호출 상한 (기존 스캔 몫을 넉넉히 남김)
RUN_SECONDS = 18000               # 한 번 실행에 DART 를 부르는 최대 시간(5시간). 16:20 크론 뒤 약 21:30 까지
PAUSE = 0.15
RETRY_WAITS = (3, 10, 30)          # 잘린 JSON·연결 끊김·시간 초과면 이만큼 쉬고 다시(최대 3번). 그래도 안 되면 그 작업만 건너뜀
REPRTS = ("11013", "11012", "11014", "11011")
COLS = ["code", "corp_code", "bsns_year", "reprt_code", "period_end", "account", "value_3m", "value_cum", "fs_div", "rcept_no", "rcept_dt",
        "first_rcept_dt", "is_amended", "value_origin", "available_from", "fetched_at"]


def run_seconds() -> int:
    """SWINGBOT_HIST_RUN_SECONDS(양의 정수)가 있으면 그 값, 없거나 잘못되면 RUN_SECONDS."""
    try:
        v = int(os.environ.get("SWINGBOT_HIST_RUN_SECONDS", ""))
    except ValueError:
        return RUN_SECONDS
    return v if v > 0 else RUN_SECONDS


class Stop(Exception):
    """오늘 몫을 다 씀 → 내일 이어서."""


class Skip(Exception):
    """한 호출이 다시 시도해도 깨짐 → 그 작업만 건너뛰고(완료 표시 안 함) 다음 실행에서 다시 집는다."""


def stat_line(s: dict | None) -> str:
    """하루 DART 호출 기록 한 줄(키·주소 없음)."""
    if not s:
        return "기록 없음"
    ok = s.get("ok", 0)
    return (f"호출 {s.get('calls', 0)}건(성공 {ok}), 평균 {s.get('ms', 0) / ok / 1000 if ok else 0:.2f}초·최대 {s.get('max_ms', 0) / 1000:.2f}초, "
            f"재시도 {s.get('retries', 0)}, 건너뜀 {s.get('skipped', 0)}" + (f", 오류 {s['errors']}" if s.get("errors") else ""))


# ---------- 저장 ----------
def open_db(bt: Path) -> sqlite3.Connection:
    bt.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(bt / "history.db")
    con.executescript("""
    create table if not exists meta (k text primary key, v text);
    create table if not exists done (job text primary key);
    create table if not exists acnt (corp text, year int, reprt text, kind text, fs text, rcept_no text, th real, th_add real,
      fr real, fr_add real, dt text, fr_dt text, fetched_at text, primary key (corp, year, reprt, kind, fs));
    create table if not exists filings (corp text, rcept_no text, rcept_dt text, name text, primary key (corp, rcept_no));
    """)
    return con


def get(con, k: str):
    r = con.execute("select v from meta where k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else None


def put(con, k: str, v) -> None:
    with con:
        con.execute("insert or replace into meta values (?,?)", (k, json.dumps(v, ensure_ascii=False)))


def write_csv(path: Path, cols: list[str], rows: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def now() -> str:
    return datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")


# ---------- A. VKOSPI · 거래일 ----------
def index_days(kis, code: str, start: date, end: date, name: str | None = None) -> tuple[dict, str | None]:
    """최근 → 과거로 70일씩. ({날짜: 종가}, 중간에 끊긴 이유). 이름이 다르면 ValueError(아무것도 저장하지 않게)."""
    seen: dict[str, float] = {}
    while end >= start:
        s = max(start, end - timedelta(days=PAGE_DAYS - 1))
        try:
            nm, rows = kis.index_page(code, s, end)
        except (KisError, OSError) as e:
            return seen, f"{s}~{end}: {e}"
        if rows and name and (nm or "").replace(" ", "").upper() != name:
            raise ValueError(f"지수 이름이 {name} 이 아님: {nm!r} → 저장 안 함")
        seen.update({r["date"]: r["close"] for r in rows if s.isoformat() <= r["date"] <= end.isoformat()})
        end = s - timedelta(days=1)
    return seen, None


def trading_days(con, kis, today: date) -> list[str]:
    """코스피 0001 일자(어제까지). 끊기면 저장하지 않는다(가운데가 비지 않게)."""
    days = get(con, "days") or []
    start = date.fromisoformat(days[-1]) + timedelta(days=1) if days else START
    new, err = index_days(kis, KOSPI, start, today - timedelta(days=1))
    if err:
        raise RuntimeError(f"거래일(코스피) 수집 끊김 {err}")
    days = sorted(set(days) | set(new))
    put(con, "days", days)
    return days


def collect_vkospi(con, kis, bt: Path, today: date) -> None:
    if get(con, "vkospi_done"):
        return
    rows, err = index_days(kis, VKOSPI, START, today - timedelta(days=1), "VKOSPI")
    if rows and len(rows) >= len(read_csv(bt / "vkospi.csv")):      # 더 일찍 끊긴 날이 앞서 받은 긴 파일을 덮지 않게
        at = now()
        write_csv(bt / "vkospi.csv", ["date", "close", "source", "fetched_at"],
                  [{"date": d, "close": rows[d], "source": "kis:FHKUP03500100:U:" + VKOSPI, "fetched_at": at} for d in sorted(rows)])
        if not err:
            put(con, "vkospi_done", at)
    print(f"VKOSPI {len(rows)}일 받음" + (f", 끊김 {err}" if err else "" if rows else " (빈 응답, 파일 안 만듦)"))
    trading_days(con, kis, today)


# ---------- B. DART ----------
def make_plan(bt: Path, corp: dict, today: date, http=None) -> dict:
    """대상 종목을 처음 한 번 정해 굳힌다(날마다 묶음이 바뀌면 이어받기가 어긋난다)."""
    uni = read_csv(bt / "universe.csv")
    if uni:
        codes = {r["code"].zfill(6) for r in uni}
        dead = sum(1 for r in uni if r.get("delisted"))
        note = f"universe.csv {len(codes)}종목, 상장폐지 {dead}" + ("" if dead else " → 생존편향 있음")
    else:
        listed = {s["code"] for s in master.load(http)[0]}
        if len(listed) < 1000:
            raise RuntimeError(f"종목 마스터가 너무 적다({len(listed)}) → 대상을 정하지 않음")
        extra = {c for c in corp if re.fullmatch(r"\d{5}0", c)} - listed
        codes = listed | extra
        note = f"생존편향 있음: 상장폐지 목록 없음. 상장 {len(listed)} + 고유번호 파일에만 있는 코드 {len(extra)}(상폐·코넥스 등 구분 못 함)"
    return {"corps": {c: corp[c] for c in sorted(codes) if c in corp}, "unmapped": sorted(c for c in codes if c not in corp),
            "note": note, "last_year": today.year}


def jobs(plan: dict) -> list[tuple[str, int, str, list[str]]]:
    corps = sorted(set(plan["corps"].values()))
    return [(f"acnt:{y}:{rp}:{i}", y, rp, corps[i:i + 100]) for y in range(START.year, plan["last_year"] + 1) for rp in REPRTS
            if not (y == plan["last_year"] and rp == "11011") for i in range(0, len(corps), 100)]


def collect_dart(con, key: str, kis, bt: Path, today: date, http=None) -> None:
    if get(con, "dart_done"):
        return
    t0, ck, sk, limit = time.time(), f"calls:{today}", f"dartstat:{today}", run_seconds()
    net = {"err": ""}

    def raw(url):                      # 주고받기 자체가 깨졌는지 표시(DART 가 준 status 오류와 구분). 주소엔 키가 있어 남기지 않는다
        try:
            return (http or dart._get)(url)
        except Exception as e:
            net["err"] = type(e).__name__
            raise

    def note(ms: int, err: str = "", retry: bool = False, skip: bool = False) -> None:
        s = get(con, sk) or {}
        s["calls"] = s.get("calls", 0) + 1
        if not err:
            s["ok"], s["ms"], s["max_ms"] = s.get("ok", 0) + 1, s.get("ms", 0) + ms, max(s.get("max_ms", 0), ms)
        else:
            s.setdefault("errors", {})[err] = s.get("errors", {}).get(err, 0) + 1
        s["retries"], s["skipped"] = s.get("retries", 0) + retry, s.get("skipped", 0) + skip
        put(con, sk, s)

    def call(fn, *a):
        for i in range(len(RETRY_WAITS) + 1):
            n = get(con, ck) or 0
            if n >= DART_DAILY_CAP or time.time() - t0 > limit:
                raise Stop(f"오늘 DART {n}건에서 멈춤 → 다음 실행에서 이어서")
            put(con, ck, n + 1)        # 실패한 호출도 한도에 들어간다고 보고 먼저 센다
            net["err"], c0 = "", time.time()
            try:
                r = fn(key, *a, raw)
            except Exception as e:     # JSONDecodeError·UnicodeDecodeError(=ValueError), 잘린 zip, 연결 끊김·시간 초과(raw 표시)
                broken = net["err"] or (type(e).__name__ if isinstance(e, (ValueError, EOFError, zipfile.BadZipFile)) else "")
                if not broken:         # DART 가 준 오류(한도 020 등)는 다시 불러도 같다 → 기록만 하고 그대로 올린다
                    m = re.match(r"DART (\d{3}) ", str(e))
                    note(0, "status" + m.group(1) if m else type(e).__name__)
                    raise
                last = i == len(RETRY_WAITS)
                note(round((time.time() - c0) * 1000), broken, retry=not last, skip=last)
                msg = dart.mask(f"{type(e).__name__}: {e}", key)[:200]
                if last:
                    raise Skip(f"DART {a[0] if a else fn.__name__} {len(RETRY_WAITS)}번 다시 해도 실패 → 이 작업 건너뜀: {msg}") from None
                print(f"DART 응답 깨짐({broken}) → {RETRY_WAITS[i]}초 뒤 다시 {i + 1}/{len(RETRY_WAITS)}: {msg}")
                time.sleep(RETRY_WAITS[i])
                continue
            note(round((time.time() - c0) * 1000))
            time.sleep(PAUSE)
            return r

    plan = get(con, "plan")
    if not plan:
        plan = make_plan(bt, call(dart.corp_codes), today, http)
        put(con, "plan", plan)
        write_csv(bt / "dart_unmapped.csv", ["code"], [{"code": c} for c in plan["unmapped"]])
    done, skipped = {r[0] for r in con.execute("select job from done")}, []
    for job, y, rp, corps in jobs(plan):
        if job in done:
            continue
        try:
            j = call(dart.get_json, "fnlttMultiAcnt.json", {"corp_code": ",".join(corps), "bsns_year": str(y), "reprt_code": rp})
        except Skip as e:              # 완료 표시를 안 하니 다음 실행이 다시 집는다
            print(job, e)
            skipped.append(job)
            continue
        at, rows = now(), []
        for r in j.get("list") or []:
            kind, v = dart.account_kind(r.get("account_nm")), [dart._num(r.get(k)) for k in ("thstrm_amount", "thstrm_add_amount", "frmtrm_amount", "frmtrm_add_amount")]
            if kind and r.get("sj_div") == "IS" and r.get("fs_div") in ("CFS", "OFS") and (v[0] is not None or v[1] is not None):
                rows.append((r["corp_code"], y, rp, kind, r["fs_div"], r.get("rcept_no") or "", *v, r.get("thstrm_dt") or "", r.get("frmtrm_dt") or "", at))
        with con:                      # 줄과 완료 표시를 함께 저장 → 어디서 끊겨도 이어진다
            con.executemany("insert or ignore into acnt values (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.execute("insert into done values (?)", (job,))
    # 공시목록은 값보다 나중에 받는다(값이 가리키는 접수번호가 목록에 꼭 있도록)
    for (corp,) in con.execute("select distinct corp from acnt order by corp").fetchall():
        if f"list:{corp}" in done:
            continue
        rows, page, pages = [], 1, 1
        try:
            while page <= pages:
                j = call(dart.get_json, "list.json", {"corp_code": corp, "bgn_de": START.strftime("%Y%m%d"), "end_de": today.strftime("%Y%m%d"),
                                                      "last_reprt_at": "N", "pblntf_ty": "A", "page_no": str(page), "page_count": "100"})
                rows += [(corp, r["rcept_no"], r["rcept_dt"], r.get("report_nm") or "") for r in j.get("list") or []]
                page, pages = page + 1, int(j.get("total_page") or 1)
        except Skip as e:              # 쪽 하나라도 빠지면 그 회사는 저장하지 않고 다음 실행에서 처음부터
            print(f"list:{corp}", e)
            skipped.append(f"list:{corp}")
            continue
        with con:
            con.executemany("insert or replace into filings values (?,?,?,?)", rows)
            con.execute("insert into done values (?)", (f"list:{corp}",))
    if skipped:
        raise Stop(f"이번 실행에서 건너뛴 작업 {len(skipped)}개({', '.join(skipped[:5])}{' …' if len(skipped) > 5 else ''}) "
                   "→ 다음 실행에서 다시, dart_fin.csv 는 다 받은 뒤에 만든다")
    out, info = build(con, plan, trading_days(con, kis, today))
    if not out:
        raise RuntimeError("DART 결과 0줄 → 파일 안 만듦")
    write_csv(bt / "dart_fin.csv", COLS, out)
    put(con, "build", info)
    put(con, "dart_done", now())


def next_day(days: list[str], d: str) -> str:
    """d 다음 거래일. 달력이 d 를 덮지 못하면 빈칸(추정하지 않는다)."""
    i = bisect_right(days, d)
    return days[i] if d and days and days[0] <= d and i < len(days) else ""


def period_end(s: str) -> str:
    m = re.findall(r"(\d{4})\.(\d{2})\.(\d{2})", s or "")
    return "-".join(m[-1]) if m else ""


def build(con, plan: dict, days: list[str]) -> tuple[list[dict], dict]:
    """history.db → dart_fin.csv 줄. 날짜는 전부 '그 값을 실은 접수번호'를 따라간다."""
    info = Counter()
    by_no, groups = {}, defaultdict(list)
    for corp, no, dt, name in con.execute("select corp, rcept_no, rcept_dt, name from filings order by rcept_dt, rcept_no"):
        base = re.sub(r"^(\[[^\]]*\]\s*)+", "", name).replace(" ", "")      # '[기재정정]분기보고서 (2020.03)' → '분기보고서(2020.03)'
        by_no[(corp, no)] = (dt, (corp, base))
        groups[(corp, base)].append((no, dt, name.startswith("[")))

    def stamp(corp, no) -> dict:
        dt, g = by_no.get((corp, no), ("", None))
        if not dt or dt != no[:8]:
            info["no_match" if not dt else "date_mismatch"] += 1
            return {"rcept_no": no, "rcept_dt": "", "first_rcept_dt": "", "is_amended": "", "available_from": ""}
        iso = lambda x: f"{x[:4]}-{x[4:6]}-{x[6:]}"  # noqa: E731
        fno, fdt, fam = groups[g][0]
        me = next(x for x in groups[g] if x[0] == no)
        info["later_amendment"] += any(x[0] > no and x[2] for x in groups[g])
        return {"rcept_no": no, "rcept_dt": iso(dt), "first_rcept_dt": "" if fam else iso(fdt),     # 맨 앞이 정정본이면 최초본을 모르는 것
                "is_amended": int(me[2] or no != fno), "available_from": next_day(days, iso(dt))}

    best: dict[tuple, tuple] = {}
    for r in con.execute("select corp, year, reprt, kind, fs, rcept_no, th, th_add, fr, fr_add, dt, fr_dt, fetched_at from acnt order by fs"):
        best.setdefault(r[:4], r)           # CFS 가 OFS 보다 앞 → 연결 우선
    out = []
    num = lambda v: "" if v is None else f"{v:.0f}"  # noqa: E731
    for code, corp in plan["corps"].items():
        for kind in ("op", "rev"):
            for y in range(START.year, plan["last_year"] + 1):
                rep = {rp: best[(corp, y, rp, kind)] for rp in REPRTS if (corp, y, rp, kind) in best}

                def add(r, year, end, v3, cum, origin, st):
                    out.append({"code": code, "corp_code": corp, "bsns_year": year, "reprt_code": r[2], "period_end": period_end(end), "account": kind,
                                "value_3m": num(v3), "value_cum": num(cum), "fs_div": r[4], "value_origin": origin, "fetched_at": r[12], **st})

                stamps = {rp: stamp(corp, r[5]) for rp, r in rep.items()}
                cums = {}
                for rp, r in rep.items():
                    th, th_add, fr, fr_add = r[6:10]
                    annual, q1 = rp == "11011", rp == "11013"
                    cums[rp] = th if annual or (q1 and th_add is None) else th_add
                    add(r, y, r[10], None if annual else th, cums[rp], "reported", stamps[rp])
                    prev = fr if annual else fr_add
                    if y == START.year and prev is not None:
                        add(r, y - 1, r[11], prev if q1 else None, prev, "comparative", stamps[rp])     # 접수일은 2015년 보고서 것
                a, q, h, p = (rep.get(x) for x in ("11011", "11014", "11012", "11013"))
                if a and q and None not in (cums["11011"], cums["11014"]):
                    if a[4] != q[4]:
                        info["q4_fs_skip"] += 1
                    else:
                        sa, sq = stamps["11011"], stamps["11014"]
                        both = lambda k: max(sa[k], sq[k]) if sa[k] != "" and sq[k] != "" else ""  # noqa: E731,B023
                        late = sq if sq["rcept_dt"] > sa["rcept_dt"] else sa
                        add(a, y, a[10], cums["11011"] - cums["11014"], None, "derived_q4",
                            {"rcept_no": late["rcept_no"], **{k: both(k) for k in ("rcept_dt", "first_rcept_dt", "is_amended", "available_from")}})
                if h and p and h[4] == p[4] and None not in (h[6], h[7], p[6]):
                    info["sum_total"] += 1
                    info["sum_ok"] += abs(p[6] + h[6] - h[7]) <= max(1, abs(h[7]) * 0.001)
    return out, dict(info)


# ---------- 요약 ----------
def status(bt: Path = BT) -> None:
    if not (bt / "history.db").exists():
        print("과거 자료: 수집 0건 (아직 한 번도 안 돎)")
        return
    con = open_db(bt)
    try:
        days, plan, info = get(con, "days") or [], get(con, "plan"), get(con, "build") or {}
        vk = [r["date"] for r in read_csv(bt / "vkospi.csv")]
        if vk:
            have = set(vk)
            print(f"vkospi.csv {len(vk)}줄, {vk[0]} ~ {vk[-1]}, 날짜 중복 {len(vk) - len(have)}, 코스피 {len(days)}거래일 대비 "
                  f"첫 날짜 전 {sum(d < vk[0] for d in days)}일·사이 빠진 날 {sum(vk[0] <= d <= vk[-1] and d not in have for d in days)}일"
                  + (" (거래일 달력 없음, 대조 못 함)" if not days else "") + (" 완료" if get(con, "vkospi_done") else " 미완료"))
        else:
            print("vkospi.csv 없음 (0건)")
        if not plan:
            print("dart_fin.csv 없음 (0건, 대상 종목도 아직 안 정함)")
            return
        n_job = con.execute("select count(*) from done where job like 'acnt:%'").fetchone()[0]
        n_list = con.execute("select count(*) from done where job like 'list:%'").fetchone()[0]
        n_corp = con.execute("select count(distinct corp) from acnt").fetchone()[0]
        calls = con.execute("select k, v from meta where k like 'calls:%' order by k desc limit 1").fetchone()
        print(f"DART 대상: {plan['note']} / 고유번호 못 찾음 {len(plan['unmapped'])}종목(dart_unmapped.csv)")
        print(f"DART 진행: 실적 묶음 {n_job}/{len(jobs(plan))}, 공시목록 {n_list}/{n_corp}사(지금까지 값이 나온 회사), "
              f"최근 호출 {calls[0][6:] + ' ' + calls[1] + '건' if calls else '없음'}{', 완료' if get(con, 'dart_done') else ''}")
        for k, v in con.execute("select k, v from meta where k like 'dartstat:%' order by k desc limit 3").fetchall()[::-1]:
            print(f"DART 응답 {k[9:]}: {stat_line(json.loads(v))}")      # 줄어드는 원인(응답 지연 / DART 쪽 제한) 가리기용
    finally:
        con.close()
    fin = read_csv(bt / "dart_fin.csv")
    if not fin:
        print("dart_fin.csv 없음 (0건, 다 받은 뒤에 만든다)")
        return
    ends = sorted(r["period_end"] for r in fin if r["period_end"])
    print(f"dart_fin.csv {len(fin)}줄, 기간 끝 {ends[0] if ends else '없음'} ~ {ends[-1] if ends else '없음'}, {dict(Counter(r['value_origin'] for r in fin))}")
    print(f"  접수일 없는 줄 {sum(not r['rcept_dt'] for r in fin)}, available_from 빈 줄 {sum(not r['available_from'] for r in fin)}")
    print(f"  보고서 단위(계정마다 1번씩 셈): 목록에 없는 접수번호 {info.get('no_match', 0)}, 번호 앞 8자리와 접수일 다름 {info.get('date_mismatch', 0)}, "
          f"값의 접수본 뒤에 다른 정정·첨부본이 또 있음 {info.get('later_amendment', 0)}")
    print(f"  4분기 계산 건너뜀(연결·별도 다름) {info.get('q4_fs_skip', 0)}, 3개월 뜻 대조(1분기+2분기=반기 누적) {info.get('sum_ok', 0)}/{info.get('sum_total', 0)}")
    for y in sorted({r["bsns_year"] for r in fin}):
        rows = [r for r in fin if r["bsns_year"] == y]
        known = [r for r in rows if r["is_amended"] != ""]
        am = sum(r["is_amended"] == "1" for r in known)
        print(f"  {y}: {len({r['code'] for r in rows})}종목 {len(rows)}줄, 정정본 값 {am}/{len(known)}" + (f" ({am / len(known) * 100:.1f}%)" if known else ""))


def main(argv=None, kis=None, http=None, bt: Path = BT) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    if ap.parse_args(argv).status:
        status(bt)
        return 0
    env = load_env()
    key, secrets = env.get("DART_API_KEY"), [env.get(k) for k in ("DART_API_KEY", "KIS_APP_KEY", "KIS_APP_SECRET", "SUPABASE_SERVICE_KEY")]
    today = datetime.now(timezone(timedelta(hours=9))).date()
    con = open_db(bt)
    try:
        kis = kis or Kis(env["KIS_APP_KEY"], env["KIS_APP_SECRET"])
        steps = [("VKOSPI", lambda: collect_vkospi(con, kis, bt, today))]
        if key:
            steps.append(("DART", lambda: collect_dart(con, key, kis, bt, today, http)))
        else:
            print("DART 키 없음 → 과거 실적 수집 건너뜀")
        for name, fn in steps:              # 하나가 실패해도 다른 하나는 돈다
            try:
                fn()
            except Stop as e:
                print(e)
            except Exception as e:
                print(f"{name} 수집 실패:", dart.mask(f"{type(e).__name__}: {e}", *secrets))
    finally:
        con.close()
    status(bt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
