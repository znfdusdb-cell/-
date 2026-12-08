"""한국투자증권 Open API — 시세 조회 + 소액 실전 주문(order_cash·ccld). 주문은 bot.live.real 만 부른다(스위치 기본 꺼짐).

- 접근 토큰: 24시간 유효, 발급은 1분 1회 제한 → 파일 캐시(600 권한), 만료 1시간 전 재발급
- 일봉: inquire-daily-itemchartprice (FHKST03010100), 1회 최대 100건, 수정주가(FID_ORG_ADJ_PRC=0)
- 페이징: 받은 봉 중 가장 오래된 날 하루 전을 다음 종료일로. 빈 응답이면 멈춘다(무한 루프 방지)
- 유량: 실전 초당 20건 → 여유 있게 초당 약 12건
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

from .config import HOME

REAL = "https://openapi.koreainvestment.com:9443"
TOKEN_FILE = HOME / "kis_token.json"
MIN_INTERVAL = 0.085


class KisError(RuntimeError):
    pass


class Kis:
    def __init__(self, app_key: str, app_secret: str, base: str = REAL, http=None):
        self.key, self.secret, self.base = app_key, app_secret, base
        self._http = http or _http_json
        self._last = 0.0
        self._token = None

    # ---------- 토큰 ----------
    def token(self) -> str:
        if self._token:
            return self._token
        if TOKEN_FILE.exists():
            try:
                c = json.loads(TOKEN_FILE.read_text())
                if c.get("app_key_tail") == self.key[-6:] and datetime.fromisoformat(c["expires"]) - timedelta(hours=1) > datetime.now():
                    self._token = c["token"]
                    return self._token
            except Exception:
                pass
        res = self._http("POST", self.base + "/oauth2/tokenP", {"content-type": "application/json"},
                         {"grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret})
        tok = res.get("access_token")
        if not tok:
            raise KisError(f"토큰 발급 실패: {res.get('error_description') or res.get('msg1') or res}")
        exp = res.get("access_token_token_expired") or (datetime.now() + timedelta(seconds=int(res.get("expires_in", 86400)))).strftime("%Y-%m-%d %H:%M:%S")
        HOME.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(json.dumps({"token": tok, "expires": exp.replace(" ", "T"), "app_key_tail": self.key[-6:]}))
        TOKEN_FILE.chmod(0o600)
        self._token = tok
        return tok

    def _get(self, path: str, tr_id: str, params: dict) -> dict:
        wait = MIN_INTERVAL - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        headers = {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {self.token()}",
                   "appkey": self.key, "appsecret": self.secret, "tr_id": tr_id, "custtype": "P"}
        for attempt in range(4):
            self._last = time.time()
            res = self._http("GET", self.base + path + "?" + urllib.parse.urlencode(params), headers, None)
            if res.get("rt_cd") == "0":
                return res
            if res.get("msg_cd") == "EGW00201" and attempt < 3:  # 초당 거래건수 초과 → 잠깐 쉬고 다시
                time.sleep(1.0 + attempt)
                continue
            if res.get("msg_cd") == "OPSQ0008" and attempt < 3:  # 한투 쪽 중계(MCI) 일시 오류 → 조금 길게 쉬고 다시
                time.sleep(3.0 * (attempt + 1))
                continue
            raise KisError(f"{tr_id} {params.get('FID_INPUT_ISCD', '')}: {res.get('msg_cd')} {res.get('msg1')}")
        raise KisError("재시도 초과")

    # ---------- 현재가 (연습 모드 장중 폴링) ----------
    def price(self, code: str) -> dict:
        """현재가·당일 누적 거래량 (inquire-price FHKST01010100)."""
        res = self._get("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100",
                        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
        o = res.get("output") or {}
        return {"price": int(float(o.get("stck_prpr") or 0)), "volume": int(float(o.get("acml_vol") or 0))}

    # ---------- 주문 (소액 실전, bot.live.real 전용) ----------
    def _post(self, path: str, tr_id: str, body: dict) -> dict:
        wait = MIN_INTERVAL - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        headers = {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {self.token()}",
                   "appkey": self.key, "appsecret": self.secret, "tr_id": tr_id, "custtype": "P"}
        self._last = time.time()
        res = self._http("POST", self.base + path, headers, body)   # 주문은 재시도하지 않는다(두 번 들어가면 안 됨)
        if res.get("rt_cd") != "0":
            raise KisError(f"{tr_id} {body.get('PDNO', '')}: {res.get('msg_cd')} {res.get('msg1')}")
        return res

    def order_cash(self, account: str, side: str, code: str, qty: int, price: int, dvsn: str) -> dict:
        """주식주문(현금). side buy=TTTC0012U, sell=TTTC0011U. dvsn 00 지정가, 01 시장가, 11 IOC 지정가.
        account = '12345678-01'. → {'odno', 'time'}"""
        cano, prdt = account.split("-")
        res = self._post("/uapi/domestic-stock/v1/trading/order-cash", "TTTC0012U" if side == "buy" else "TTTC0011U", {
            "CANO": cano, "ACNT_PRDT_CD": prdt, "PDNO": code, "ORD_DVSN": dvsn,
            "ORD_QTY": str(int(qty)), "ORD_UNPR": "0" if dvsn == "01" else str(int(price))})
        o = res.get("output") or {}
        return {"odno": o.get("ODNO") or o.get("odno"), "time": o.get("ORD_TMD") or o.get("ord_tmd")}

    def ccld(self, account: str, odno: str, day: date) -> dict:
        """주식일별주문체결조회(TTTC0081R)로 주문 1건의 체결 수량·평균가. → {'qty', 'avg', 'ordered'}"""
        cano, prdt = account.split("-")
        d = day.strftime("%Y%m%d")
        res = self._get("/uapi/domestic-stock/v1/trading/inquire-daily-ccld", "TTTC0081R", {
            "CANO": cano, "ACNT_PRDT_CD": prdt, "INQR_STRT_DT": d, "INQR_END_DT": d, "SLL_BUY_DVSN_CD": "00",
            "INQR_DVSN": "00", "PDNO": "", "CCLD_DVSN": "00", "ORD_GNO_BRNO": "", "ODNO": odno, "INQR_DVSN_3": "00",
            "INQR_DVSN_1": "", "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""})
        rows = [r for r in res.get("output1") or [] if str(r.get("odno", "")).lstrip("0") == str(odno).lstrip("0")]
        if not rows:
            return {"qty": 0, "avg": 0.0, "ordered": 0}
        r = rows[0]
        return {"qty": int(float(r.get("tot_ccld_qty") or 0)), "avg": float(r.get("avg_prvs") or 0),
                "ordered": int(float(r.get("ord_qty") or 0))}

    # ---------- 일봉 ----------
    def daily_page(self, code: str, start: date, end: date) -> tuple[str | None, list[dict]]:
        res = self._get("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100", {
            "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
            "FID_INPUT_DATE_1": start.strftime("%Y%m%d"), "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
            "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0",
        })
        name = (res.get("output1") or {}).get("hts_kor_isnm")
        return name, parse_candles(code, res.get("output2") or [])

    def daily(self, code: str, start: date, end: date) -> tuple[str | None, list[dict]]:
        """start~end 일봉 전부 (날짜 오름차순, 중복 제거)."""
        seen: dict[str, dict] = {}
        name = None
        cur_end = end
        for _ in range(60):  # 안전장치: 60페이지 = 약 24년
            if cur_end < start:
                break
            nm, rows = self.daily_page(code, start, cur_end)
            name = name or nm
            new = [r for r in rows if r["date"] not in seen]
            if not new:
                break
            for r in new:
                seen[r["date"]] = r
            oldest = min(r["date"] for r in new)
            cur_end = date.fromisoformat(oldest) - timedelta(days=1)
        return name, [seen[k] for k in sorted(seen)]

    # ---------- 업종·지수 일봉 (bot.history) ----------
    def index_page(self, code: str, start: date, end: date) -> tuple[str | None, list[dict]]:
        """국내업종 기간별시세 일봉 (inquire-daily-indexchartprice FHKUP03500100). (지수 이름, [{date, close}])"""
        res = self._get("/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", "FHKUP03500100", {
            "FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code,
            "FID_INPUT_DATE_1": start.strftime("%Y%m%d"), "FID_INPUT_DATE_2": end.strftime("%Y%m%d"), "FID_PERIOD_DIV_CODE": "D",
        })
        out = []
        for r in res.get("output2") or []:
            d, c = (r.get("stck_bsop_date") or "").strip(), float(r.get("bstp_nmix_prpr") or 0)
            if len(d) == 8 and c > 0:
                out.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "close": c})
        return (res.get("output1") or {}).get("hts_kor_isnm"), out


def parse_candles(code: str, rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        d = (r.get("stck_bsop_date") or "").strip()
        if len(d) != 8:
            continue
        o, h, l, c = (int(float(r.get(k) or 0)) for k in ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr"))
        if c <= 0:
            continue
        out.append({"code": code, "date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "open": o or c, "high": h or c, "low": l or c,
                    "close": c, "volume": int(float(r.get("acml_vol") or 0)), "source": "kis"})
    return out


def _http_json(method: str, url: str, headers: dict, body):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            raise KisError(f"HTTP {e.code} {url.split('?')[0]}") from None
