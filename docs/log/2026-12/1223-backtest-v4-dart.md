# 12/23 백테스트 v4 — DART 포인트인타임 실적 거름 (일감 4081)
- 지시서: research swingbot_backtest_v4_spec_2026-12-23. 결과: research swingbot_backtest_v4_result.
- 새 파일 bot/backtest/fundamentals.py: dart_fin.csv 에서 날짜 d 에 알 수 있던 값만(available_from<=d, 같은 분기는 가장 늦은 접수본, 4분기는 derived_q4).
- 판정 E1(영업이익 YoY>=25%·매출 YoY>0) / E2(+앞 분기 25%) / EU(그날 시장 상태 trade 면 40%, 시장 상태는 t-1 값). 계산 불가 = 탈락, 사유 no_data·fs_div_mismatch·prior_le0·stale·below.
- 최근 분기 = d 에 보이던 영업이익 줄 중 가장 늦은 분기. 그 분기 3개월 값이 없으면 no_data(옛 분기로 내려가지 않음).
- 새 파일 bot/backtest/run_v4.py: 사다리 L3(v3 재현 확인 후에만 다음 단계)·L7·L8·L9·L10·L8n(참고). VKOSPI 는 5분위 진단만.
- 엔진(engine.py)·통과 기준·v3 숫자·bot/live·scan.py 는 바꾸지 않았다. 신호를 실적으로 거른 뒤 v3 simulate 그대로.
- 시험: 가짜 자료 9개 추가(공개 다음 날·정정·fs_div·전년 0 이하·derived_q4·stale·E2/EU·계산불가=통과·재현 비교).
