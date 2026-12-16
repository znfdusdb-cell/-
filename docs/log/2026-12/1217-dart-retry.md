# 12/17 DART 응답 깨짐 재시도 (일감 3581)

- 왜: 12/16 실행이 'JSONDecodeError: Unterminated string ... char 747697'(잘린 큰 JSON) 하나로 DART 수집 전체가 끝났다. 하루 호출 268→133으로 줄어드는 중.
- 무엇: bot/history.py collect_dart 의 call()
  - 잘린 JSON·깨진 글자·잘린 zip·연결 끊김·시간 초과(주고받기 자체 오류)는 RETRY_WAITS(3·10·30초) 쉬고 최대 3번 다시.
  - 그래도 안 되면 Skip → 그 작업만 완료 표시 없이 건너뛰고 다음 작업·공시목록을 계속. 다음 실행이 다시 집는다.
  - 건너뛴 게 있으면 dart_fin.csv 를 만들지 않고 Stop(다 받은 뒤에 만든다).
  - DART 가 준 status 오류(020 한도 등)는 다시 불러도 같아서 재시도 없이 예전처럼 올린다.
  - 재시도도 하루 상한(calls:날짜)에 센다. 대상·상한·5시간 규칙은 그대로.
- 기록: meta 'dartstat:날짜' = {calls, ok, ms, max_ms, retries, skipped, errors{종류: 수}}. --status 에 최근 3일 'DART 응답 날짜: 호출·평균·최대·재시도·건너뜀·오류' 줄.
- 서버 상태 문(GET /agent/swingbot/bt/status)의 calls_by_day 옆 표시는 bium-brain 쪽 코드라 이 PR 밖. 로그(--status 출력)에는 바로 나온다.
- 시험: bot/test_history.py 4개 추가(잘린 JSON 2번 뒤 성공 / 4번 다 잘림 → 건너뛰고 계속 → 다음날 그것만 다시 / 연결 끊김·키 가림 / 020 은 재시도 안 함). 실서버에서는 안 돌려 봤다.
