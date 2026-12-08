-- 소액 실전 주문 (회장 지시 2026-12-09). 스위치는 기본 꺼짐, 상한 숫자는 비워 둔다(회장이 12/10 정함).
-- 값이 하나라도 비어 있거나 live_enabled 가 'on' 이 아니면 bot.live.loop --live 는 주문 없이 끝난다.
insert into sb_settings (key, value) values
  ('live_enabled',        'off'),  -- 실전 스위치. 회장이 'on' 으로 바꿔야 주문
  ('live_max_order_krw',  null),   -- 1회 주문 금액 상한 (원)
  ('live_max_total_krw',  null),   -- 총 투입 금액 상한 (원, 보유 매수 금액 합)
  ('live_max_positions',  null),   -- 동시 보유 종목 수 상한
  ('live_daily_loss_krw', null)    -- 하루 실현 손실 한도 (원). 넘으면 그날 신규 매수 중지
on conflict (key) do nothing;
