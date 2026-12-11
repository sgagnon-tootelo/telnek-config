-- AME-10 : tâches pg_cron des appels sortants. NE PAS EXÉCUTER sans l'accord de Sylvain.
-- Ce fichier n'est PAS une migration (pas appliqué automatiquement).
-- Prérequis : migration 20261211120000_outbound_calls.sql appliquée, Edge Function
-- outbound-dispatch déployée (verify_jwt = false) avec ses secrets, pg_net actif.

-- 1) Jeton partagé dans le Vault (même valeur que le secret OUTBOUND_DISPATCH_TOKEN
--    de l'Edge Function et que OUTBOUND_DISPATCH_TOKEN dans les secrets Streamlit).
--    Générer la valeur hors de ce fichier, ne jamais la committer :
-- select vault.create_secret('<jeton aléatoire>', 'outbound_dispatch_token',
--   'Jeton pg_cron / Streamlit -> Edge Function outbound-dispatch');

-- 2) Répartiteur : chaque minute.
select cron.schedule(
  'outbound-dispatch',
  '* * * * *',
  $cmd$
  select net.http_post(
    url := 'https://aecyhnokyzlnxlyvrcmc.supabase.co/functions/v1/outbound-dispatch',
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'x-outbound-token', (select decrypted_secret from vault.decrypted_secrets
                           where name = 'outbound_dispatch_token')),
    body := '{"mode":"run"}'::jsonb,
    timeout_milliseconds := 30000
  );
  $cmd$
);

-- 3) Nettoyage des appels coincés : toutes les 5 minutes.
select cron.schedule('outbound-reaper', '*/5 * * * *', $cmd$ select public.outbound_reap_stuck(); $cmd$);

-- Désactiver d'urgence :
-- select cron.alter_job((select jobid from cron.job where jobname = 'outbound-dispatch'), active := false);
