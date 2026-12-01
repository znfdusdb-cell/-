# bot/ — 스윙봇 VPS 프로그램 (지금은 일봉 적재만)

조회 전용. 주문 함수는 없다. 표준 라이브러리만 써서 pip 설치가 필요 없다(Python 3.8+).

## 설치 (VPS에서 한 번)
```
bash <(curl -fsSL https://raw.githubusercontent.com/znfdusdb-cell/-/claude/swingbot-control-site-o6sory/bot/install.sh)
```
키 4개(한투 APP Key/Secret, Supabase 주소, Supabase service_role 키)를 묻는다. 입력은 화면에 안 보이고 `~/.swingbot/env`(권한 600)에만 저장된다. 다시 실행하면 코드만 최신으로 받고, 엔터를 치면 기존 키를 유지한다.

## 하는 일
- `python3 -m bot.load_candles` : sb_stocks 실제 종목(is_seed=false)의 일봉. 실제 일봉이 250개 미만이면 2년치, 아니면 최근 10일. 실제 일봉을 넣은 종목의 가짜 일봉은 지운다.
- `python3 -m bot.setups` : 실제 일봉으로 셋업 계산(트렌드 템플레이트 1~7, 52주, 베이스, 흔들림 T, 피봇·C 박스 휴리스틱, 거래량) → sb_setups(data_source='bot'). TT8·UV-4 배수·체크리스트 ⑥⑦은 보류.
- 크론: 평일 한국시간 16:20 `bot.daily`(최신 코드 자동 받기 → 일봉 → 셋업). 기록 `~/.swingbot/load.log`.
- `--check` : 한투·Supabase 연결만 확인 (DB 쓰기 없음). `--full` : 전 종목 2년치 다시.

## 한투 API 메모
토큰 24시간, 발급 1분 1회 제한(파일 캐시). 일봉 1회 100건, 수정주가. 실전 초당 20건 → 초당 약 12건으로 호출. 빈 응답이면 페이징 멈춤.

## 레이더 (bot.scan)
전 종목(보통주) 매일 스캔. 일봉은 VPS `~/.swingbot/cache.db`(sqlite)에만. 유동성(1,000원·거래대금 10억) → RS 백분위 70+ → 트렌드 템플레이트 1~7 → DART 실적(최근 2기간 영업이익 +25%, 매출 증가) → 하루 최대 10개 레이더 투입(actor=bot). 요약 sb_scans. 첫 실행은 전 종목 1년 반치라 15분 안팎.

## 과거 자료 수집 (bot.history, 조회 전용)
- `bot.daily` 맨 뒤에서 돈다. 출력은 VPS `~/.swingbot/bt/` 에만: `vkospi.csv`, `dart_fin.csv`, `dart_unmapped.csv`(고유번호 못 찾은 종목), 이어받기용 `history.db`. 레포·Supabase 에 올리지 않는다.
- DART 는 하루 3,000건·한 번에 1시간까지, 다음 날 이어서. 다 받기 전엔 `dart_fin.csv` 를 만들지 않는다. 끝나면 다시 돌지 않는다.
- `available_from` = 그 값을 실은 접수본(정정본이면 정정본)의 접수일 다음 거래일. 접수일을 확인 못 하면 빈칸 → 백테스트에서 뺀다. 정정 전 값은 복원되지 않는다.
- 4분기는 연간 줄(reported, 누적만)과 계산 줄(derived_q4, 3개월만)이 따로다. 2014 비교값(comparative)은 누적만 있다(1분기는 3개월 = 누적).
- 대상은 `bt/universe.csv` 가 있으면 그것, 없으면 한투 마스터 + DART 고유번호 파일에 남은 종목코드(이때 '생존편향 있음').
- `python3 -m bot.history --status` : 줄 수, 기간, 연도별 종목 수, 정정 비율, 접수일 없는 줄 수.

## 연습 모드 (bot.live, 주문 없음 — 주문서 기록만)
- `bot.daily` 끝에 `bot.live.watch`: 유니버스·보유 중 2단계+피봇 최대 40개 → sb_watchlist.
- `python3 -m bot.live.loop` : 평일 08:50 크론 시작, 09:00~15:30 현재가 폴링. EN-1(피봇 돌파 + 11:00 기준 누적 거래량 ≥ 50일 평균 x 0.5)·EN-2(피봇 x 1.03 이하)·sb_can_buy → SZ-1 수량(리스크 1.25%, 손절 6%)·RR-1 2:1 → sb_orders_log(source='practice'). 연습 보유는 `~/.swingbot/practice_positions.json`, EX-1 손절 매도 주문서, EX-3 본전 이동은 `practice_events.jsonl`. 기록 `~/.swingbot/live.log`, 실패 알림 줄은 `live.alert`.
- 퇴출 연동(`bot.live.exits`, 11/27): 연습 보유는 sb_positions(account='practice')에 매수·EX-3 손절선·매도(closed_at·exit_price·realized_pnl·r_multiple)를 기록하고, json 은 캐시(루프 시작 때 DB 우선으로 맞춤). `bot.daily` 가 셋업 뒤·감시 목록 앞에 종가 퇴출 판정(20일선 아래 종가 3거래일 연속·종가 < 진입 때 C 박스 하단) → 다음 장 첫 조회가 EX-5 매도. 루프 시작 때 stage='exited' 종목의 연습 보유 → 첫 조회가 UV-3 매도(note 에 sb_stage_log 승인 시각). 우선순위 EX-1 > EX-5·UV-3 > EX-3. 2R 절반 익절은 연습에 없음. 마이그레이션 `20261127_10_practice_exit.sql` 적용 전엔 캐시로만 돈다.
- `python3 -m bot.live.loop --replay 2026-05-01..2026-10-31` : 캐시 일봉 근사 재생(고가>피봇이면 max(시가,피봇) 체결) → `replay_orders.jsonl` → 위반 검사.
- `python3 -m bot.live.audit [--file ...]` : 주문서 30장을 규칙표와 대조, 위반 0 이면 종료 코드 0.
