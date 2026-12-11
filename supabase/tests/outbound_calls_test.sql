\set ON_ERROR_STOP 1
-- legal hours (Toronto): Wed 2026-12-09 08:59 no, 09:00 yes, 21:15 yes, 21:16 no; Sat 10:00 yes 17:46 no
select outbound_is_legal_time('2026-12-09 08:59-05','America/Toronto') a, outbound_is_legal_time('2026-12-09 09:00-05','America/Toronto') b,
 outbound_is_legal_time('2026-12-09 21:15-05','America/Toronto') c, outbound_is_legal_time('2026-12-09 21:16-05','America/Toronto') d,
 outbound_is_legal_time('2026-12-12 10:00-05','America/Toronto') e, outbound_is_legal_time('2026-12-12 17:46-05','America/Toronto') f;
-- next slot from Fri 22:00 with Mon-Fri 10-17 window -> Mon 10:00
select outbound_next_slot('2026-12-11 22:00-05','America/Toronto','{1,2,3,4,5}','10:00','17:00') at time zone 'America/Toronto' as next_mon;
select outbound_next_slot('2026-12-12 09:00-05','America/Toronto') at time zone 'America/Toronto' as next_sat_any;
-- setup recipients + campaign (window whole day, all days so test runs any time)
insert into outbound_recipients (id, client_id, display_name, phone_e164, consent_type) values
 ('00000000-0000-0000-0000-000000000001','telnekdev','Sylvain','+15145550199','express'),
 ('00000000-0000-0000-0000-000000000002','telnekdev','Sans consentement','+15145550001','none'),
 ('00000000-0000-0000-0000-000000000003','cloudlius','Other','+15145550002','express');
insert into outbound_campaigns (id, client_id, enabled, days_of_week, window_start, window_end) values
 ('00000000-0000-0000-0000-0000000000c1','telnekdev', true, '{1,2,3,4,5,6,7}','00:00','23:59');
insert into outbound_campaign_recipients values ('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-000000000001'),('00000000-0000-0000-0000-0000000000c1','00000000-0000-0000-0000-000000000002');
select outbound_enqueue_due() enq1, outbound_enqueue_due() enq2_should_be_0;
select count(*) queued from outbound_calls;
-- claim (result depends on whether now() is legal hours)
select now() at time zone 'America/Toronto' now_tor, outbound_is_legal_time(now(),'America/Montreal') legal_now;
select * from outbound_claim_due(5);
select status, blocked_reason, scheduled_for at time zone 'America/Toronto' sched from outbound_calls;
-- force a dispatching call to test events regardless of hour
update outbound_calls set status='dispatching' where status='queued' and recipient_id='00000000-0000-0000-0000-000000000001';
select id as cid from outbound_calls where recipient_id='00000000-0000-0000-0000-000000000001' \gset
select outbound_call_event(:'cid','dispatched','{"room_name":"outbound-x-human-agent","dispatch_id":"AD_1"}');
select outbound_call_event(:'cid','started','{"room_name":"outbound-x-human-agent"}');
select outbound_call_event(:'cid','answered','{"twilio_call_sid":"CA123"}');
select outbound_call_event(:'cid','ended','{"outcome":"voicemail","transcript":"Amélie: bonjour"}');
select outbound_call_event(:'cid','ended','{"outcome":"completed"}') second_end_ignored;
select trigger, attempt, status, outcome, scheduled_for at time zone 'America/Toronto' sched from outbound_calls where recipient_id='00000000-0000-0000-0000-000000000001' order by attempt;
select direction, status, caller_number, transcript, twilio_call_sid from appels where direction='outbound';
select count(*) inbound_only_in_view from vw_appels_clients; select total_appels from vw_stats_appels_clients;
-- retry of retry: attempt 2 ends voicemail -> no 3rd
update outbound_calls set status='dispatching' where attempt=2 returning id as rid \gset
select outbound_call_event(:'rid','ended','{"outcome":"no_answer"}');
select count(*) total_calls_for_sylvain from outbound_calls where recipient_id='00000000-0000-0000-0000-000000000001';
-- DNC
insert into outbound_calls (client_id, recipient_id, to_number, trigger) values ('telnekdev','00000000-0000-0000-0000-000000000001','+15145550199','manual') returning id as mid \gset
select outbound_call_event(:'mid','do_not_call','{}');
select do_not_contact from outbound_recipients where id='00000000-0000-0000-0000-000000000001';
select * from outbound_claim_due(5, :'mid');
select status, blocked_reason from outbound_calls where id=:'mid';
-- reaper
insert into outbound_calls (client_id, to_number, trigger, status, dispatched_at) values ('telnekdev','+15145559999','manual','dispatching', now()-interval '10 minutes');
select outbound_reap_stuck() reaped;
-- RLS: client user of cloudlius cannot see telnekdev recipients
insert into profiles values ('11111111-1111-1111-1111-111111111111','client','cloudlius');
grant usage on schema public to authenticated;
set role authenticated; select set_config('test.uid','11111111-1111-1111-1111-111111111111',false);
select client_id, count(*) visible_recipients from outbound_recipients group by 1;
select count(*) visible_calls from outbound_calls;
do $$ begin begin perform outbound_enqueue_due(); raise notice 'BAD: authenticated can enqueue'; exception when insufficient_privilege then raise notice 'OK: enqueue denied'; end; end $$;
do $$ begin begin insert into outbound_recipients (client_id, phone_e164) values ('telnekdev','+15145551234'); raise notice 'BAD insert other client'; exception when others then raise notice 'OK: cross-client insert denied (%)', sqlstate; end; end $$;
reset role;
