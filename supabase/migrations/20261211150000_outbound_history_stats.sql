-- AME-10 : Historique avec les appels sortants + statistiques entrant / sortant / total.
-- NE PAS APPLIQUER sans l'accord de Sylvain. Prerequis : 20261211120000_outbound_calls.sql.
--
-- - Nouvelle vue vw_appels_historique : memes colonnes que vw_appels_clients, plus
--   direction et outbound_call_id, SANS filtre de direction (entrants + sortants).
--   Utilisee uniquement par la page Historique.
-- - Nouvelle vue vw_stats_appels_direction : une ligne par client et par direction
--   (inbound / outbound), avec les compteurs sortants (repondus, boite vocale,
--   sans reponse, echecs).
-- - vw_appels_clients et vw_stats_appels_clients restent INCHANGEES (entrants
--   seulement) : tableau de bord, statistiques actuelles et agent inchanges.

CREATE OR REPLACE VIEW public.vw_appels_historique WITH (security_invoker = true) AS
SELECT a.id, a.client_id, a.room_name, a.caller_number, a.caller_name, a.formatted_caller,
  a.started_at, a.ended_at, a.duration_seconds, a.transfer_mode, a.transfer_attempted,
  a.transfer_success, a.transfer_to_number, a.transfer_department, a.transfer_phone_ext,
  a.message_taken, a.message_name, a.message_number, a.message_reason, a.status,
  a.created_at, a.updated_at, a.transfer_client_name, a.appointment_booked,
  a.appointment_start, a.appointment_name, a.appointment_number, a.appointment_reason,
  a.twilio_call_sid, a.recording_url, a.transcript, a.transcript_json, a.recording_sid,
  a.reminder_sent, a.google_event_id, a.appointment_confirmed, a.appointment_cancelled,
  a.latency_metrics, a.estimated_cost_usd, a.cost_breakdown, c.company_name,
  to_char(a.started_at AT TIME ZONE 'America/Montreal', 'YYYY-MM-DD') AS call_date,
  to_char(a.started_at AT TIME ZONE 'America/Montreal', 'HH24:MI') AS call_time,
  CASE a.status
    WHEN 'completed' THEN 'Terminé'
    WHEN 'abandoned' THEN 'Abandonné'
    WHEN 'transferred' THEN 'Transféré'
    WHEN 'voicemail' THEN 'Message vocal'
    ELSE a.status
  END AS status_label,
  CASE WHEN a.appointment_booked THEN 'RDV réservé' ELSE '' END AS appointment_status_badge,
  CASE
    WHEN NOT COALESCE(a.appointment_booked, false) THEN ''
    WHEN COALESCE(a.appointment_cancelled, false) THEN '❌ Annulé'
    WHEN COALESCE(a.appointment_confirmed, false) THEN '✅ Confirmé'
    ELSE '⏳ À confirmer'
  END AS statut_rdv,
  a.direction,
  a.outbound_call_id
FROM public.appels a
LEFT JOIN public.clients c ON c.id = a.client_id
;

GRANT SELECT ON public.vw_appels_historique TO anon, authenticated, service_role;

CREATE OR REPLACE VIEW public.vw_stats_appels_direction
WITH (security_invoker = true)
AS
SELECT
  a.client_id,
  a.direction,
  count(*)::integer AS total_appels,
  count(*) FILTER (WHERE a.status = 'completed')::integer AS appels_completes,
  count(*) FILTER (WHERE a.status = 'voicemail')::integer AS boites_vocales,
  count(*) FILTER (WHERE a.status = 'missed')::integer AS sans_reponse,
  count(*) FILTER (WHERE a.status = 'in_progress')::integer AS en_cours,
  count(*) FILTER (WHERE COALESCE(a.appointment_booked, false))::integer AS rdv_reserves,
  count(*) FILTER (WHERE COALESCE(a.appointment_confirmed, false))::integer AS rdv_confirmes,
  count(*) FILTER (WHERE COALESCE(a.appointment_cancelled, false))::integer AS rdv_annules,
  round(avg(a.duration_seconds), 1) AS duree_moyenne_sec
FROM public.appels a
GROUP BY a.client_id, a.direction;

GRANT SELECT ON public.vw_stats_appels_direction TO anon, authenticated, service_role;
