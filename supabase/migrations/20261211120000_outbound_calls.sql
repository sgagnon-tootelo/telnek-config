-- AME-10 : appels sortants automatisés (courtoisie ; confirmation de RDV plus tard).
-- Tables : outbound_recipients, outbound_campaigns, outbound_campaign_recipients,
-- outbound_calls ; appels.direction + appels.outbound_call_id.
-- Le planificateur (pg_cron -> Edge Function outbound-dispatch) et l'agent
-- « amelie-outbound » passent par les fonctions SECURITY DEFINER ci-dessous
-- (service_role seulement). Heures CRTC appliquées côté serveur.
-- NE PAS APPLIQUER sans l'accord de Sylvain.

-- ---------------------------------------------------------------------------
-- appels : direction (les vues et stats existantes ne montrent que l'entrant)
-- ---------------------------------------------------------------------------
ALTER TABLE public.appels
  ADD COLUMN IF NOT EXISTS direction text NOT NULL DEFAULT 'inbound';
DO $$ BEGIN
  ALTER TABLE public.appels ADD CONSTRAINT appels_direction_check
    CHECK (direction IN ('inbound', 'outbound'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
ALTER TABLE public.appels ADD COLUMN IF NOT EXISTS outbound_call_id uuid;

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.outbound_recipients (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  client_id text NOT NULL REFERENCES public.clients(id) ON DELETE CASCADE,
  display_name text NOT NULL DEFAULT '',
  phone_e164 text NOT NULL CHECK (phone_e164 ~ '^\+[1-9][0-9]{7,14}$'),
  email text,
  preferred_channel text NOT NULL DEFAULT 'call'
    CHECK (preferred_channel IN ('call', 'sms', 'email')),
  language text NOT NULL DEFAULT 'fr-CA',
  timezone text,                       -- NULL = fuseau du client
  consent_type text NOT NULL DEFAULT 'none'
    CHECK (consent_type IN ('none', 'express', 'existing_relationship')),
  consent_source text,
  consent_at timestamptz,
  do_not_contact boolean NOT NULL DEFAULT false,
  do_not_contact_at timestamptz,
  do_not_contact_reason text,
  notes text,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT outbound_recipients_client_phone_unique UNIQUE (client_id, phone_e164)
);
CREATE INDEX IF NOT EXISTS outbound_recipients_client_idx
  ON public.outbound_recipients (client_id);

CREATE TABLE IF NOT EXISTS public.outbound_campaigns (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  client_id text NOT NULL REFERENCES public.clients(id) ON DELETE CASCADE,
  name text NOT NULL DEFAULT 'Courtoisie',
  call_type text NOT NULL DEFAULT 'courtesy'
    CHECK (call_type IN ('courtesy', 'appointment_confirmation')),
  channel text NOT NULL DEFAULT 'call' CHECK (channel IN ('call', 'sms', 'email')),
  purpose text NOT NULL DEFAULT 'un appel de courtoisie',
  enabled boolean NOT NULL DEFAULT false,
  days_of_week smallint[] NOT NULL DEFAULT '{1,2,3,4,5}',  -- ISO : 1 = lundi … 7 = dimanche
  window_start time NOT NULL DEFAULT '10:00',
  window_end time NOT NULL DEFAULT '17:00',
  timezone text,                                          -- NULL = fuseau du client
  start_date date,
  end_date date,
  recurrence_days integer CHECK (recurrence_days IS NULL OR recurrence_days > 0), -- NULL = une seule fois
  max_attempts smallint NOT NULL DEFAULT 2 CHECK (max_attempts BETWEEN 1 AND 3),   -- 2 = 1 rappel
  retry_delay_minutes integer NOT NULL DEFAULT 120 CHECK (retry_delay_minutes >= 15),
  daily_cap integer NOT NULL DEFAULT 50 CHECK (daily_cap BETWEEN 1 AND 1000),
  max_concurrent smallint NOT NULL DEFAULT 1 CHECK (max_concurrent BETWEEN 1 AND 5),
  require_consent boolean NOT NULL DEFAULT true,
  voicemail_policy text NOT NULL DEFAULT 'leave_message'
    CHECK (voicemail_policy IN ('leave_message', 'hang_up')),
  created_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT outbound_campaigns_window_check CHECK (window_start < window_end),
  CONSTRAINT outbound_campaigns_client_type_unique UNIQUE (client_id, call_type)
);

CREATE TABLE IF NOT EXISTS public.outbound_campaign_recipients (
  campaign_id uuid NOT NULL REFERENCES public.outbound_campaigns(id) ON DELETE CASCADE,
  recipient_id uuid NOT NULL REFERENCES public.outbound_recipients(id) ON DELETE CASCADE,
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (campaign_id, recipient_id)
);

CREATE TABLE IF NOT EXISTS public.outbound_calls (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  client_id text NOT NULL REFERENCES public.clients(id) ON DELETE CASCADE,
  campaign_id uuid REFERENCES public.outbound_campaigns(id) ON DELETE SET NULL,
  recipient_id uuid REFERENCES public.outbound_recipients(id) ON DELETE SET NULL,
  to_number text NOT NULL CHECK (to_number ~ '^\+[1-9][0-9]{7,14}$'),
  call_type text NOT NULL DEFAULT 'courtesy'
    CHECK (call_type IN ('courtesy', 'appointment_confirmation')),
  purpose text,
  trigger text NOT NULL DEFAULT 'schedule' CHECK (trigger IN ('schedule', 'manual', 'retry')),
  requested_by text,
  attempt smallint NOT NULL DEFAULT 1,
  parent_call_id uuid REFERENCES public.outbound_calls(id) ON DELETE SET NULL,
  scheduled_for timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued', 'dispatching', 'dialing', 'answered',
    'completed', 'voicemail', 'no_answer', 'busy', 'failed', 'cancelled', 'blocked')),
  outcome text,
  blocked_reason text,
  error text,
  room_name text,
  dispatch_id text,
  trunk_id text,
  caller_id text,
  sip_call_id text,
  twilio_call_sid text,
  appel_id uuid REFERENCES public.appels(id) ON DELETE SET NULL,
  dispatched_at timestamptz,
  started_at timestamptz,
  answered_at timestamptz,
  ended_at timestamptz,
  duration_seconds integer,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS outbound_calls_due_idx
  ON public.outbound_calls (scheduled_for) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS outbound_calls_client_created_idx
  ON public.outbound_calls (client_id, created_at DESC);
-- Un seul appel actif à la fois par destinataire.
CREATE UNIQUE INDEX IF NOT EXISTS outbound_calls_one_active_per_recipient
  ON public.outbound_calls (recipient_id)
  WHERE recipient_id IS NOT NULL
    AND status IN ('queued', 'dispatching', 'dialing', 'answered');

DO $$ BEGIN
  ALTER TABLE public.appels ADD CONSTRAINT appels_outbound_call_id_fkey
    FOREIGN KEY (outbound_call_id) REFERENCES public.outbound_calls(id) ON DELETE SET NULL;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- updated_at
CREATE OR REPLACE FUNCTION public.set_outbound_updated_at()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at = now(); RETURN NEW; END; $$;

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['outbound_recipients', 'outbound_campaigns', 'outbound_calls'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I_set_updated_at ON public.%I', t, t);
    EXECUTE format('CREATE TRIGGER %I_set_updated_at BEFORE UPDATE ON public.%I
                    FOR EACH ROW EXECUTE FUNCTION public.set_outbound_updated_at()', t, t);
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- Heures permises (CRTC) : lun-ven 9 h 00-21 h 30, sam-dim 10 h 00-18 h 00,
-- heure locale de la personne appelée. Dernier départ 15 min avant la fin.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.outbound_is_legal_time(p_at timestamptz, p_tz text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
  WITH l AS (SELECT (p_at AT TIME ZONE coalesce(nullif(p_tz, ''), 'America/Toronto')) AS ts)
  SELECT CASE WHEN extract(isodow FROM ts) BETWEEN 1 AND 5
              THEN ts::time >= time '09:00' AND ts::time <= time '21:15'
              ELSE ts::time >= time '10:00' AND ts::time <= time '17:45' END
  FROM l;
$$;

-- Prochain instant >= p_from qui respecte à la fois les heures CRTC et la plage
-- de la campagne (jours ISO + heures locales). NULL si rien dans 14 jours.
CREATE OR REPLACE FUNCTION public.outbound_next_slot(
  p_from timestamptz,
  p_tz text,
  p_days smallint[] DEFAULT '{1,2,3,4,5,6,7}',
  p_start time DEFAULT '00:00',
  p_end time DEFAULT '23:59'
) RETURNS timestamptz LANGUAGE plpgsql STABLE SET search_path = public AS $$
DECLARE
  tz text := coalesce(nullif(p_tz, ''), 'America/Toronto');
  local_from timestamp := p_from AT TIME ZONE tz;
  d date;
  dow int;
  s time;
  e time;
  cand timestamp;
BEGIN
  FOR i IN 0..14 LOOP
    d := local_from::date + i;
    dow := extract(isodow FROM d);
    CONTINUE WHEN NOT (dow = ANY (coalesce(p_days, '{1,2,3,4,5,6,7}')));
    IF dow <= 5 THEN s := time '09:00'; e := time '21:15';
    ELSE s := time '10:00'; e := time '17:45'; END IF;
    s := greatest(s, p_start);
    e := least(e, p_end);
    CONTINUE WHEN s > e;
    cand := greatest(local_from, d + s);
    IF cand <= d + e THEN
      RETURN cand AT TIME ZONE tz;
    END IF;
  END LOOP;
  RETURN NULL;
END; $$;

-- ---------------------------------------------------------------------------
-- Planificateur : crée les appels dus des campagnes actives.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.outbound_enqueue_due()
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  c record;
  tz text;
  today date;
  used int;
  n int;
  total int := 0;
BEGIN
  FOR c IN
    SELECT oc.*, cl.timezone AS client_tz
    FROM outbound_campaigns oc
    JOIN clients cl ON cl.id = oc.client_id AND cl.active
    WHERE oc.enabled AND oc.channel = 'call'
  LOOP
    tz := coalesce(nullif(c.timezone, ''), nullif(c.client_tz, ''), 'America/Toronto');
    today := (now() AT TIME ZONE tz)::date;
    CONTINUE WHEN c.start_date IS NOT NULL AND today < c.start_date;
    CONTINUE WHEN c.end_date IS NOT NULL AND today > c.end_date;
    -- dans la plage de la campagne maintenant (heure du client) ?
    CONTINUE WHEN outbound_next_slot(now(), tz, c.days_of_week, c.window_start, c.window_end)
                  IS DISTINCT FROM now();
    SELECT count(*) INTO used FROM outbound_calls oc2
      WHERE oc2.campaign_id = c.id AND oc2.trigger = 'schedule'
        AND (oc2.created_at AT TIME ZONE tz)::date = today;
    CONTINUE WHEN used >= c.daily_cap;

    INSERT INTO outbound_calls (client_id, campaign_id, recipient_id, to_number, call_type,
                                purpose, trigger, attempt, scheduled_for)
    SELECT c.client_id, c.id, r.id, r.phone_e164, c.call_type, c.purpose, 'schedule', 1, now()
    FROM outbound_campaign_recipients cr
    JOIN outbound_recipients r ON r.id = cr.recipient_id
    WHERE cr.campaign_id = c.id
      AND r.client_id = c.client_id
      AND r.active AND NOT r.do_not_contact
      AND (NOT c.require_consent OR r.consent_type <> 'none')
      AND NOT EXISTS (SELECT 1 FROM outbound_calls a
                      WHERE a.recipient_id = r.id
                        AND a.status IN ('queued', 'dispatching', 'dialing', 'answered'))
      AND NOT EXISTS (SELECT 1 FROM outbound_calls p
                      WHERE p.campaign_id = c.id AND p.recipient_id = r.id
                        AND p.trigger = 'schedule'
                        AND (c.recurrence_days IS NULL
                             OR p.created_at > now() - make_interval(days => c.recurrence_days)))
    ORDER BY r.created_at
    LIMIT (c.daily_cap - used)
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
    total := total + n;
  END LOOP;
  RETURN total;
END; $$;

-- ---------------------------------------------------------------------------
-- Réservation des appels dus (FOR UPDATE SKIP LOCKED) + barrières serveur :
-- client actif, ne-pas-appeler, consentement, campagne active, heures CRTC,
-- concurrence. Retourne les appels à lancer (jsonb) avec trunk / numéro affiché.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.outbound_claim_due(p_limit integer DEFAULT 5, p_only_id uuid DEFAULT NULL)
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  oc outbound_calls%ROWTYPE;
  cl clients%ROWTYPE;
  r outbound_recipients%ROWTYPE;
  camp outbound_campaigns%ROWTYPE;
  tz text;
  nxt timestamptz;
  active_n int;
  claimed int := 0;
BEGIN
  FOR oc IN
    SELECT * FROM outbound_calls
    WHERE status = 'queued' AND scheduled_for <= now()
      AND (p_only_id IS NULL OR id = p_only_id)
    ORDER BY scheduled_for
    FOR UPDATE SKIP LOCKED
    LIMIT greatest(p_limit, 1) * 4
  LOOP
    EXIT WHEN claimed >= greatest(p_limit, 1);
    SELECT * INTO cl FROM clients WHERE id = oc.client_id;
    r := NULL; camp := NULL;
    IF oc.recipient_id IS NOT NULL THEN
      SELECT * INTO r FROM outbound_recipients WHERE id = oc.recipient_id;
    END IF;
    IF oc.campaign_id IS NOT NULL THEN
      SELECT * INTO camp FROM outbound_campaigns WHERE id = oc.campaign_id;
    END IF;
    tz := coalesce(nullif(r.timezone, ''), nullif(cl.timezone, ''), 'America/Toronto');

    IF NOT coalesce(cl.active, false) THEN
      UPDATE outbound_calls SET status = 'blocked', blocked_reason = 'client_inactive' WHERE id = oc.id;
      CONTINUE;
    END IF;
    IF r.id IS NOT NULL AND r.do_not_contact THEN
      UPDATE outbound_calls SET status = 'blocked', blocked_reason = 'do_not_contact' WHERE id = oc.id;
      CONTINUE;
    END IF;
    IF r.id IS NOT NULL AND NOT r.active THEN
      UPDATE outbound_calls SET status = 'cancelled', blocked_reason = 'recipient_inactive' WHERE id = oc.id;
      CONTINUE;
    END IF;
    IF coalesce(camp.require_consent, true) AND coalesce(r.consent_type, 'none') = 'none' THEN
      UPDATE outbound_calls SET status = 'blocked', blocked_reason = 'no_consent' WHERE id = oc.id;
      CONTINUE;
    END IF;
    IF oc.trigger <> 'manual' AND (camp.id IS NULL OR NOT camp.enabled) THEN
      UPDATE outbound_calls SET status = 'cancelled', blocked_reason = 'campaign_disabled' WHERE id = oc.id;
      CONTINUE;
    END IF;
    IF NOT outbound_is_legal_time(now(), tz) THEN
      IF oc.trigger = 'manual' THEN
        UPDATE outbound_calls SET status = 'blocked', blocked_reason = 'outside_legal_hours' WHERE id = oc.id;
      ELSE
        nxt := outbound_next_slot(now(), tz, camp.days_of_week, camp.window_start, camp.window_end);
        IF nxt IS NULL THEN
          UPDATE outbound_calls SET status = 'cancelled', blocked_reason = 'no_slot' WHERE id = oc.id;
        ELSE
          UPDATE outbound_calls SET scheduled_for = nxt WHERE id = oc.id;
        END IF;
      END IF;
      CONTINUE;
    END IF;
    IF oc.trigger <> 'manual' THEN
      SELECT count(*) INTO active_n FROM outbound_calls
        WHERE client_id = oc.client_id AND status IN ('dispatching', 'dialing', 'answered');
      CONTINUE WHEN active_n >= coalesce(camp.max_concurrent, 1);
    END IF;
    IF coalesce(cl.outbound_sip_trunk_id, '') = '' OR coalesce(cl.callee_number, '') = '' THEN
      UPDATE outbound_calls SET status = 'blocked', blocked_reason = 'no_trunk_or_caller_id' WHERE id = oc.id;
      CONTINUE;
    END IF;

    UPDATE outbound_calls
      SET status = 'dispatching', dispatched_at = now(),
          trunk_id = cl.outbound_sip_trunk_id, caller_id = cl.callee_number
      WHERE id = oc.id;
    claimed := claimed + 1;
    RETURN NEXT jsonb_build_object(
      'id', oc.id,
      'client_id', oc.client_id,
      'to_number', oc.to_number,
      'call_type', oc.call_type,
      'purpose', coalesce(nullif(oc.purpose, ''), camp.purpose, 'un appel de courtoisie'),
      'attempt', oc.attempt,
      'trigger', oc.trigger,
      'trunk_id', cl.outbound_sip_trunk_id,
      'caller_id', cl.callee_number,
      'company_name', cl.company_name,
      'agent_name', coalesce(nullif(cl.agent_name, ''), 'Amélie'),
      'language', coalesce(r.language, cl.primary_language, 'fr-CA'),
      'recipient_name', r.display_name,
      'leave_voicemail', coalesce(camp.voicemail_policy, 'leave_message') = 'leave_message'
    );
  END LOOP;
  RETURN;
END; $$;

-- ---------------------------------------------------------------------------
-- Événements de l'Edge Function et de l'agent : dispatched | started | answered
-- | do_not_call | ended | failed | blocked. Synchronise appels et planifie le
-- rappel unique (boîte vocale / pas de réponse) dans les heures permises.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.outbound_call_event(p_call_id uuid, p_event text, p_data jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  oc outbound_calls%ROWTYPE;
  camp outbound_campaigns%ROWTYPE;
  r outbound_recipients%ROWTYPE;
  cl clients%ROWTYPE;
  v_appel uuid;
  v_status text;
  v_outcome text;
  v_appel_status text;
  v_dur int;
  v_retry uuid;
  v_when timestamptz;
  tz text;
BEGIN
  SELECT * INTO oc FROM outbound_calls WHERE id = p_call_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('ok', false, 'error', 'unknown_call');
  END IF;
  p_data := coalesce(p_data, '{}'::jsonb);

  IF p_event = 'dispatched' THEN
    UPDATE outbound_calls SET room_name = coalesce(p_data->>'room_name', room_name),
      dispatch_id = coalesce(p_data->>'dispatch_id', dispatch_id)
      WHERE id = oc.id;

  ELSIF p_event = 'started' THEN
    IF oc.appel_id IS NULL THEN
      INSERT INTO appels (client_id, room_name, caller_number, status, started_at,
                          direction, outbound_call_id)
      VALUES (oc.client_id, coalesce(p_data->>'room_name', oc.room_name, 'outbound-' || oc.id),
              oc.to_number, 'in_progress', now(), 'outbound', oc.id)
      RETURNING id INTO v_appel;
    ELSE
      v_appel := oc.appel_id;
    END IF;
    UPDATE outbound_calls SET status = CASE WHEN status IN ('queued', 'dispatching') THEN 'dialing' ELSE status END,
      started_at = coalesce(started_at, now()), appel_id = v_appel,
      room_name = coalesce(p_data->>'room_name', room_name)
      WHERE id = oc.id;

  ELSIF p_event = 'answered' THEN
    UPDATE outbound_calls SET status = 'answered', answered_at = coalesce(answered_at, now()),
      twilio_call_sid = coalesce(p_data->>'twilio_call_sid', twilio_call_sid),
      sip_call_id = coalesce(p_data->>'sip_call_id', sip_call_id)
      WHERE id = oc.id AND status IN ('dispatching', 'dialing');
    IF oc.appel_id IS NOT NULL AND p_data ? 'twilio_call_sid' THEN
      UPDATE appels SET twilio_call_sid = p_data->>'twilio_call_sid' WHERE id = oc.appel_id;
    END IF;

  ELSIF p_event = 'do_not_call' THEN
    IF oc.recipient_id IS NOT NULL THEN
      UPDATE outbound_recipients SET do_not_contact = true, do_not_contact_at = now(),
        do_not_contact_reason = coalesce(p_data->>'reason', 'demande pendant l''appel')
        WHERE id = oc.recipient_id;
    END IF;

  ELSIF p_event IN ('ended', 'failed', 'blocked') THEN
    IF oc.status IN ('completed', 'voicemail', 'no_answer', 'busy', 'failed', 'cancelled', 'blocked') THEN
      RETURN jsonb_build_object('ok', true, 'ignored', 'already_final');
    END IF;
    v_outcome := coalesce(p_data->>'outcome', p_event);
    v_status := CASE
      WHEN p_event = 'blocked' THEN 'blocked'
      WHEN p_event = 'failed' THEN 'failed'
      WHEN v_outcome IN ('completed', 'callee_hung_up') THEN 'completed'
      WHEN v_outcome IN ('voicemail', 'voicemail_no_message') THEN 'voicemail'
      WHEN v_outcome = 'no_answer' THEN 'no_answer'
      WHEN v_outcome = 'busy' THEN 'busy'
      ELSE 'failed' END;
    v_appel_status := CASE v_status
      WHEN 'completed' THEN 'completed'
      WHEN 'voicemail' THEN 'voicemail'
      ELSE 'missed' END;
    v_dur := CASE WHEN oc.answered_at IS NOT NULL
                  THEN greatest(0, extract(epoch FROM now() - oc.answered_at))::int END;
    UPDATE outbound_calls SET status = v_status, outcome = v_outcome,
      blocked_reason = CASE WHEN v_status = 'blocked' THEN coalesce(p_data->>'reason', blocked_reason) ELSE blocked_reason END,
      error = coalesce(p_data->>'error', error),
      ended_at = now(), duration_seconds = v_dur
      WHERE id = oc.id;
    IF oc.appel_id IS NOT NULL THEN
      UPDATE appels SET status = v_appel_status, ended_at = now(), duration_seconds = v_dur,
        transcript = coalesce(p_data->>'transcript', transcript)
        WHERE id = oc.appel_id;
    END IF;

    -- Rappel unique (boîte vocale, pas de réponse, occupé) : campagnes seulement.
    IF v_status IN ('voicemail', 'no_answer', 'busy') AND oc.campaign_id IS NOT NULL THEN
      SELECT * INTO camp FROM outbound_campaigns WHERE id = oc.campaign_id;
      SELECT * INTO cl FROM clients WHERE id = oc.client_id;
      IF oc.recipient_id IS NOT NULL THEN
        SELECT * INTO r FROM outbound_recipients WHERE id = oc.recipient_id;
      END IF;
      IF camp.enabled AND oc.attempt < camp.max_attempts AND NOT coalesce(r.do_not_contact, false) THEN
        tz := coalesce(nullif(r.timezone, ''), nullif(camp.timezone, ''), nullif(cl.timezone, ''), 'America/Toronto');
        v_when := outbound_next_slot(now() + make_interval(mins => camp.retry_delay_minutes), tz,
                                     camp.days_of_week, camp.window_start, camp.window_end);
        IF v_when IS NOT NULL THEN
          INSERT INTO outbound_calls (client_id, campaign_id, recipient_id, to_number, call_type,
                                      purpose, trigger, attempt, parent_call_id, scheduled_for)
          VALUES (oc.client_id, oc.campaign_id, oc.recipient_id, oc.to_number, oc.call_type,
                  oc.purpose, 'retry', oc.attempt + 1, oc.id, v_when)
          ON CONFLICT DO NOTHING
          RETURNING id INTO v_retry;
        END IF;
      END IF;
    END IF;
  ELSE
    RETURN jsonb_build_object('ok', false, 'error', 'unknown_event');
  END IF;

  RETURN jsonb_build_object('ok', true, 'retry_id', v_retry, 'retry_at', v_when, 'appel_id', v_appel);
END; $$;

-- Appels bloqués en cours (agent jamais démarré, plantage) -> failed.
CREATE OR REPLACE FUNCTION public.outbound_reap_stuck()
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n int := 0; x record;
BEGIN
  FOR x IN
    SELECT id, status FROM outbound_calls
    WHERE (status = 'dispatching' AND dispatched_at < now() - interval '3 minutes')
       OR (status = 'dialing' AND coalesce(started_at, dispatched_at) < now() - interval '5 minutes')
       OR (status = 'answered' AND answered_at < now() - interval '20 minutes')
  LOOP
    PERFORM outbound_call_event(x.id, 'failed',
      jsonb_build_object('outcome', 'stuck_' || x.status, 'error', 'reaper: aucun événement de fin'));
    n := n + 1;
  END LOOP;
  RETURN n;
END; $$;

-- ---------------------------------------------------------------------------
-- Droits : fonctions du planificateur réservées à service_role.
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION public.outbound_enqueue_due() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.outbound_claim_due(integer, uuid) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.outbound_call_event(uuid, text, jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.outbound_reap_stuck() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.outbound_enqueue_due() TO service_role;
GRANT EXECUTE ON FUNCTION public.outbound_claim_due(integer, uuid) TO service_role;
GRANT EXECUTE ON FUNCTION public.outbound_call_event(uuid, text, jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.outbound_reap_stuck() TO service_role;
GRANT EXECUTE ON FUNCTION public.outbound_is_legal_time(timestamptz, text) TO authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.outbound_next_slot(timestamptz, text, smallint[], time, time) TO authenticated, service_role;

-- ---------------------------------------------------------------------------
-- RLS : admin = tout ; client = son propre client_id seulement.
-- (L'app Streamlit utilise la clé service : elle filtre aussi par client_id.)
-- ---------------------------------------------------------------------------
ALTER TABLE public.outbound_recipients ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.outbound_campaigns ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.outbound_campaign_recipients ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.outbound_calls ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['outbound_recipients', 'outbound_campaigns'] LOOP
    EXECUTE format('DROP POLICY IF EXISTS %I_all_admin ON public.%I', t, t);
    EXECUTE format('CREATE POLICY %I_all_admin ON public.%I FOR ALL TO authenticated
                    USING (public.is_admin()) WITH CHECK (public.is_admin())', t, t);
    EXECUTE format('DROP POLICY IF EXISTS %I_all_client ON public.%I', t, t);
    EXECUTE format('CREATE POLICY %I_all_client ON public.%I FOR ALL TO authenticated
                    USING (client_id = public.current_user_client_id())
                    WITH CHECK (client_id = public.current_user_client_id())', t, t);
  END LOOP;
END $$;

DROP POLICY IF EXISTS outbound_campaign_recipients_all ON public.outbound_campaign_recipients;
CREATE POLICY outbound_campaign_recipients_all ON public.outbound_campaign_recipients
  FOR ALL TO authenticated
  USING (public.is_admin() OR EXISTS (
    SELECT 1 FROM public.outbound_campaigns c
    WHERE c.id = campaign_id AND c.client_id = public.current_user_client_id()))
  WITH CHECK (public.is_admin() OR EXISTS (
    SELECT 1 FROM public.outbound_campaigns c JOIN public.outbound_recipients r ON r.client_id = c.client_id
    WHERE c.id = campaign_id AND r.id = recipient_id
      AND c.client_id = public.current_user_client_id()));

-- outbound_calls : lecture admin / client ; un client ne peut créer qu'un
-- appel de test « manual » en file pour lui-même. Les mises à jour passent par
-- les fonctions service_role.
DROP POLICY IF EXISTS outbound_calls_select ON public.outbound_calls;
CREATE POLICY outbound_calls_select ON public.outbound_calls FOR SELECT TO authenticated
  USING (public.is_admin() OR client_id = public.current_user_client_id());
DROP POLICY IF EXISTS outbound_calls_insert_manual ON public.outbound_calls;
CREATE POLICY outbound_calls_insert_manual ON public.outbound_calls FOR INSERT TO authenticated
  WITH CHECK (status = 'queued' AND trigger = 'manual'
              AND (public.is_admin() OR client_id = public.current_user_client_id()));

GRANT SELECT, INSERT, UPDATE, DELETE ON public.outbound_recipients, public.outbound_campaigns,
  public.outbound_campaign_recipients TO authenticated, service_role;
GRANT SELECT, INSERT ON public.outbound_calls TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.outbound_calls TO service_role;

-- ---------------------------------------------------------------------------
-- Vues existantes : uniquement les appels ENTRANTS (stats et historique
-- inchangés). Les appels sortants sont montrés dans la section dédiée.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW public.vw_appels_clients WITH (security_invoker = true) AS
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
  END AS statut_rdv
FROM public.appels a
LEFT JOIN public.clients c ON c.id = a.client_id
WHERE a.direction = 'inbound';

CREATE OR REPLACE VIEW public.vw_stats_appels_clients WITH (security_invoker = true) AS
SELECT client_id,
  count(*)::integer AS total_appels,
  count(*) FILTER (WHERE status = 'completed')::integer AS appels_completes,
  count(*) FILTER (WHERE COALESCE(appointment_booked, false))::integer AS rdv_reserves,
  count(*) FILTER (WHERE COALESCE(appointment_confirmed, false))::integer AS rdv_confirmes,
  count(*) FILTER (WHERE COALESCE(appointment_cancelled, false))::integer AS rdv_annules,
  round(avg(duration_seconds), 1) AS duree_moyenne_sec,
  round(100.0 * count(*) FILTER (WHERE COALESCE(appointment_booked, false))::numeric
        / NULLIF(count(*), 0)::numeric, 1) AS pourcentage_rdv
FROM public.appels a
WHERE a.direction = 'inbound'
GROUP BY client_id;
