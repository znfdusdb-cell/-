# 백테스트 시뮬레이션: 날짜별 후보를 한 번만 묶음으로 (12/17 회장 "다 고쳐")
- 왜: simulate()가 날마다 pandas 표를 한 줄씩 꺼내(itertuples) 시뮬레이션 시간의 60%쯤을 썼다(합성 데이터 cProfile).
- 고친 것: 날짜별 후보를 (종목, 피봇) 묶음으로 미리 만들어 쓴다. 정렬(RS 높은 순)·체결·청산 규칙은 건드리지 않았다.
- 확인(합성 데이터 `run_market --market KR --dummy`): simulate 3.8초 → 1.5초, 전체 5.4초 → 3.1초.
  report_KR_dummy.txt(실행 시간 줄 제외)와 trades_KR_dummy.csv가 고치기 전과 글자 하나 안 다름. `pytest bot/backtest/test_backtest.py` 16개 통과.
- 안 해 본 것: 실제 시세 데이터(데스크톱 ~/.swingbot_bt)로는 안 돌려 봤다. 실제 데이터에서 어디가 느린지는 따로 잰다.
