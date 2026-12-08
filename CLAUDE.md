# 스윙봇 관제 사이트 — Claude Code 작업 규칙

## 역할 (2026-11-05 회장 결정, 회장 원칙 39·40)
- 스윙봇 팀장은 Claude 창(투자 스윙봇 대화). 회사(bium-brain 데스크톱 개발·연구)는 팀장이 research `swingbot_*` 지시서로 맡긴 실행·데이터 일만 한다. 규칙·코드·순서는 팀장이 정한다.
- 기준점은 미너비니 방식 하나. 다른 투자 지식을 섞지 않는다. 결과에 맞춰 규칙을 고치지 않는다(RS-3), 번역 오류만 정정한다.
- 회사 쪽 작업자는 코드 수정 대신 발견 사항을 research 에 적는다. 회장에게 규칙 질문을 올리지 않는다(팀장에게).

## 시작할 때
1. bium-brain에서 `swingbot_final_spec_2026-10-06`(확정 규칙) → `swingbot_context_2026-10-06`(+erratum, erratum_2)(이유·실수 기록) 순으로 읽는다. 충돌하면 확정본 우선.
2. bium-brain에서 최신 `swingbot_backtest_*`·`swingbot_pm_log_*`·`swingbot_minervini_review_*`를 읽고 회사가 한 일을 확인한다. research_id가 `swingbot_cc_request_`로 시작하는 문서를 전부 읽고, 아직 반영 안 된 요청이 있으면 목록으로 보고한다. `search_research`는 research_id를 못 찾으니 제목 키워드 `"클로드 코드 요청"`으로 검색한다(2026-10-07 확인: `swingbot_cc_request` 검색 0건, `클로드 코드 요청` 3건).
3. 규칙이 애매하면 맥락본의 이유로 판단하고, 그래도 애매하면 구현하지 말고 비움에게 묻는다.

## 세션 저장 (클라우드 세션은 bium-claude-sync 훅이 안 돈다)
- 작업 단위가 끝날 때마다, 그리고 세션을 마치기 전에 bium-brain `save_conversation`으로 저장한다. 같은 session_id로 갱신한다.
- session_id: `claude_code_cloud:swingbot-<YYYY-MM-DD>`, topics: `claude_code`, `cloud`, `swingbot`.
- 원문 전체를 넣지 않는다(긴 원문은 안전 필터에 걸린다). 저장 형식은 작업 요약 `{날짜, 완료 항목[], 미완료 항목[], 미반영 요청 research_id[]}` 500자 안팎. 원문이 필요하면 세션 jsonl 파일을 직접 읽는다.
- 저장 후 `search_conversations`로 검색해 나오는지 확인하기 전엔 완료라고 하지 않는다.
- 주의: `save_conversation`은 같은 session_id라도 덮어쓰지 않고 행을 추가한다(2026-10-06 확인). 한 세션에 한 번만, 마지막에 저장하는 것을 원칙으로 하고, 다시 저장해야 하면 날짜 뒤에 `-v2`처럼 붙인다. `get_conversation`은 같은 session_id 행을 전부 이어붙여 돌려준다.

## Supabase 위치 (2026-10-22 확인)
- 스윙봇 sb_ 테이블은 '하이파이브 다이어리' 프로젝트(hsjerufncrjpeeiannto, 도쿄)에 있다. 서울 프로젝트(ajuhfjihqdlhzyulykvf)는 거너스 챌린지 ch_ 테이블. 인증 메일 양식도 하이파이브 프로젝트 것이 스윙봇에 쓰인다(Magic link 양식에 {{ .Token }} 코드 줄 추가함).

## 지키는 것
- 사이트는 주문을 내지 않는다. 승인과 조회만.
- 가설 작성자·체결가·체결일을 지어내지 않는다. 초안은 `claude_code`, 승인은 비움이 사이트 버튼으로.
- 숫자는 비움 화면으로 확인된 값만. 미확인이면 `is_unverified` 배지.
- 유료 서비스 추가 전엔 반드시 묻는다. 0원 유지.
- 상승 빨강, 하락 파랑. 모바일 우선. 기본은 쉬운 모드.

## 구조
- `src/lib/constants.ts` 규칙 카탈로그·체크리스트·용어, `src/lib/verify.ts` 주문 검증, `src/lib/setup-calc.ts` 52주·베이스 정의, `src/lib/krx-calendar.ts` 거래일 달력(매년 12월 갱신).
- 마이그레이션은 `supabase/migrations/` 추가만. 시드는 `src/lib/seed-data.ts` 단일 출처 → `npx tsx scripts/seed.ts --sql`로 `supabase/seed.sql` 재생성.
- 로컬 Postgres 16으로 마이그레이션·시드·트리거를 돌려본 뒤 push한다.
- `bot/` 은 VPS에서 도는 파이썬(표준 라이브러리만). 주문은 `bot/live/real.py`(소액 실전)만 — sb_settings live_enabled 기본 'off' + 실행 인자 --live + 상한 4개가 다 있어야 나간다. 키는 VPS `~/.swingbot/env` 에만. 테스트 `python3 -m unittest bot.test_bot`. 모의 계좌 없이 실전 키로 간다(비움 결정 2026-10-22): 조회 → 연습 모드(주문서 기록만) → 소액 실전.

## challenge/ — 거너스 챌린지 앱 (별도 앱, 2026-10-07)
아스날 인사이드 톡방용 챌린지 PWA. 스윙봇과 무관한 독립 Next.js 앱이며 Vercel Root Directory 를 `challenge` 로 배포한다.
규칙·구조는 `challenge/README.md`. 테이블 접두사 `ch_`, 마이그레이션은 `challenge/supabase/migrations/`. 세션 저장 session_id 는 `claude_code_cloud:challenge-<YYYY-MM-DD>`, topics `claude_code`, `cloud`, `challenge`.
