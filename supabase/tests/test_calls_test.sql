\set ON_ERROR_STOP 1
-- AME-29 : tests de la migration test_calls, sur une base JETABLE (jamais la prod).
-- Ordre (depuis la racine du dépôt) : supabase/tests/outbound_stub_schema.sql,
-- migrations/20261211120000_outbound_calls.sql,
-- migrations/20261217120000_test_calls.sql, puis ce fichier.
create or replace function auth.role() returns text language sql as $f$ select nullif(current_setting('test.role', true), '') $f$;
insert into clients (id, company_name, callee_number, active) values ('dentaire','Centre Dentaire Régional','+15145550102',true);
insert into profiles values ('00000000-0000-0000-0000-00000000000a','admin',null), ('00000000-0000-0000-0000-00000000000c','client','telnekdev');
select count(*) = 4 as four_types_seeded from test_scenarios;
select count(*) = 4 as seeded_names from test_scenarios where name in ('Prise de message', 'Heures d''ouverture', 'Adresse / comment s''y rendre', 'Prise de rendez-vous');
select requires_calendar as rdv_requires_calendar from test_scenarios where name = 'Prise de rendez-vous';
select expected_checks @> '["hours_match"]' as hours_check from test_scenarios where name = 'Heures d''ouverture';
select expected_checks @> '["address_match"]' as address_check from test_scenarios where name = 'Adresse / comment s''y rendre';
select not exists (select 1 from information_schema.columns where table_schema='public' and table_name='test_scenarios' and column_name in ('client_id','target_number')) as types_have_no_client;
select not exists (select 1 from pg_trigger where tgname = 'test_call_requests_check_client') as no_consistency_trigger;
select voice = 'rex' and max_duration_s = 180 and active from test_scenarios where name = 'Prise de message';
select is_test = false as appels_default_false from appels limit 1;
-- migration idempotente
\i supabase/migrations/20261217120000_test_calls.sql
select count(*) = 4 as seed_still_four from test_scenarios;
-- persona fictive obligatoire
do $$ begin insert into test_scenarios (name, goal, persona_name) values ('x','g','Jean Tremblay'); raise exception 'should fail'; exception when check_violation then raise notice 'persona check ok'; end $$;
-- RLS : client ne voit rien, admin voit et insère
grant usage on schema public, auth to authenticated;
set role authenticated;
set test.uid = '00000000-0000-0000-0000-00000000000c';
select count(*) = 0 as client_sees_no_type from test_scenarios;
do $$ begin insert into test_call_requests (scenario_id, client_id) select id, 'telnekdev' from test_scenarios limit 1;
  if (select count(*) from test_call_requests) > 0 then raise exception 'client inserted'; end if;
exception when insufficient_privilege then raise notice 'client insert refused ok'; end $$;
set test.uid = '00000000-0000-0000-0000-00000000000a';
select count(*) = 4 as admin_sees_types from test_scenarios;
-- client et type choisis indépendamment : même type pour deux clients
insert into test_call_requests (scenario_id, client_id, requested_by) select id, 'telnekdev', 'admin@test' from test_scenarios where name = 'Heures d''ouverture';
insert into test_call_requests (scenario_id, client_id, requested_by) select id, 'cloudlius', 'admin@test' from test_scenarios where name = 'Heures d''ouverture';
select count(*) = 2 as same_type_two_clients from test_call_requests where status='queued';
-- une seule demande active par client
do $$ begin insert into test_call_requests (scenario_id, client_id) select id, 'telnekdev' from test_scenarios where name = 'Prise de message'; raise exception 'dup allowed'; exception when unique_violation then raise notice 'one active per client ok'; end $$;
-- admin ne peut pas insérer un statut autre que queued
do $$ begin insert into test_call_requests (scenario_id, client_id, status) select id, 'dentaire', 'done' from test_scenarios limit 1; raise exception 'status allowed'; exception when insufficient_privilege then raise notice 'admin status guard ok'; end $$;
-- admin ne peut pas modifier une demande (pas de UPDATE)
do $$ begin update test_call_requests set status='done'; raise exception 'update allowed'; exception when insufficient_privilege then raise notice 'admin update refused ok'; end $$;
reset role;
-- service_role : progression + lien vers appels
update test_call_requests set status='in_progress', inbound_room_name='r1', appel_id=(select id from appels limit 1) where client_id='telnekdev';
update appels set is_test = true where room_name='r1';
update test_call_requests set status='done', report='{"passed":true}' where status <> 'done';
select status='done' and updated_at >= created_at as service_update_ok from test_call_requests where client_id='telnekdev';
-- reap : vieille demande active -> failed
insert into test_call_requests (scenario_id, client_id, requested_at) select id, 'dentaire', now() - interval '20 minutes' from test_scenarios limit 1;
select set_config('test.role','service_role',false);
select test_call_reap_stuck() = 1 as reaped_one;
select count(*) = 0 as none_active from test_call_requests where status in ('queued','dialing','in_progress');
