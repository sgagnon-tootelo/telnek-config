-- AME-29 : appels test automatisés d'Amélie par l'appelant « Rex ».
-- Tables : test_scenarios (TYPES de test génériques, sans client), test_call_requests
-- (client_id + scenario_id choisis indépendamment) ; appels.is_test.
-- Flux : telnek-config (admin) choisit un client et un type de test, insère une
-- demande « queued » puis appelle l'Edge Function test-call-dispatch
-- (service_role) qui crée la room + la dispatch de l'agent
-- (metadata {"role": "test_caller"}). L'agent compose par le trunk de TEST, met à
-- jour la demande (dialing -> in_progress -> done/failed) et écrit le rapport.
-- Côté Amélie, la ligne appels de l'appel test est marquée is_test.
-- Réservé aux administrateurs (RLS is_admin()).
-- NE PAS APPLIQUER sans l'accord de Sylvain.

-- ---------------------------------------------------------------------------
-- appels.is_test (défaut false : aucun appel existant ne change)
-- ---------------------------------------------------------------------------
ALTER TABLE public.appels
  ADD COLUMN IF NOT EXISTS is_test boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS appels_is_test_idx
  ON public.appels (client_id, started_at DESC) WHERE is_test;

-- ---------------------------------------------------------------------------
-- Types de test (génériques : le client est choisi au lancement)
-- Le gabarit « goal » peut utiliser {company_name} et {sector}. Il ne doit
-- JAMAIS contenir les réponses vérifiées (heures, adresse).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.test_scenarios (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL UNIQUE CHECK (length(btrim(name)) > 0),
  goal text NOT NULL CHECK (length(btrim(goal)) > 0),
  persona text NOT NULL DEFAULT '',
  -- Nom clairement fictif, jamais une vraie personne
  persona_name text NOT NULL DEFAULT 'Test Rex' CHECK (persona_name ILIKE '%test%'),
  persona_phone text NOT NULL DEFAULT '+15149474976'
    CHECK (persona_phone ~ '^\+[1-9][0-9]{7,14}$'),
  expected_checks jsonb NOT NULL DEFAULT '["greeting","no_transfer"]'::jsonb
    CHECK (jsonb_typeof(expected_checks) = 'array'),
  -- true : seulement pour les clients qui ont un agenda Google relié
  requires_calendar boolean NOT NULL DEFAULT false,
  voice text NOT NULL DEFAULT 'rex' CHECK (voice IN ('rex', 'sal', 'leo', 'ara', 'eve')),
  max_duration_s integer NOT NULL DEFAULT 180 CHECK (max_duration_s BETWEEN 30 AND 600),
  sort_order integer NOT NULL DEFAULT 100,
  active boolean NOT NULL DEFAULT true,
  created_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Demandes d'appel test : un client + un type de test
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.test_call_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  scenario_id uuid NOT NULL REFERENCES public.test_scenarios(id) ON DELETE CASCADE,
  client_id text NOT NULL REFERENCES public.clients(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'dialing', 'in_progress', 'done', 'failed')),
  requested_by text,
  requested_at timestamptz NOT NULL DEFAULT now(),
  dialing_at timestamptz,
  answered_at timestamptz,
  ended_at timestamptz,
  livekit_room_name text,       -- room de Rex (testcall-…-human-agent)
  livekit_dispatch_id text,
  sip_call_id text,
  twilio_call_sid text,
  inbound_room_name text,       -- room d'Amélie (= appels.room_name)
  appel_id uuid REFERENCES public.appels(id) ON DELETE SET NULL,
  report jsonb,
  report_text text,
  error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS test_call_requests_client_idx
  ON public.test_call_requests (client_id, requested_at DESC);
-- Une seule demande active par client : rend fiable le rattachement de l'appel
-- entrant (numéro de test + client + demande active) côté Amélie.
CREATE UNIQUE INDEX IF NOT EXISTS test_call_requests_one_active_per_client
  ON public.test_call_requests (client_id)
  WHERE status IN ('queued', 'dialing', 'in_progress');

-- updated_at (fonction existante de la migration AME-10)
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['test_scenarios', 'test_call_requests'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I_set_updated_at ON public.%I', t, t);
    EXECUTE format('CREATE TRIGGER %I_set_updated_at BEFORE UPDATE ON public.%I
                    FOR EACH ROW EXECUTE FUNCTION public.set_outbound_updated_at()', t, t);
  END LOOP;
END $$;

-- Demandes bloquées (agent tombé, etc.) : failed après 15 min. Non planifiée ;
-- telnek-config peut l'appeler par RPC avant d'afficher la liste.
CREATE OR REPLACE FUNCTION public.test_call_reap_stuck()
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n integer;
BEGIN
  IF NOT (public.is_admin() OR coalesce(auth.role(), '') = 'service_role') THEN
    RETURN 0;
  END IF;
  UPDATE public.test_call_requests
     SET status = 'failed', error = coalesce(error, 'timeout'), ended_at = now()
   WHERE status IN ('queued', 'dialing', 'in_progress')
     AND requested_at < now() - interval '15 minutes';
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION public.test_call_reap_stuck() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.test_call_reap_stuck() TO authenticated, service_role;

-- ---------------------------------------------------------------------------
-- RLS : administrateurs seulement (les clients ne voient rien)
-- ---------------------------------------------------------------------------
ALTER TABLE public.test_scenarios ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.test_call_requests ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS test_scenarios_all_admin ON public.test_scenarios;
CREATE POLICY test_scenarios_all_admin ON public.test_scenarios FOR ALL TO authenticated
  USING (public.is_admin()) WITH CHECK (public.is_admin());

DROP POLICY IF EXISTS test_call_requests_select_admin ON public.test_call_requests;
CREATE POLICY test_call_requests_select_admin ON public.test_call_requests
  FOR SELECT TO authenticated USING (public.is_admin());

-- L'admin ne fait qu'insérer des demandes « queued » ; le reste (statut,
-- rapport) est écrit par l'Edge Function et l'agent (service_role).
DROP POLICY IF EXISTS test_call_requests_insert_admin ON public.test_call_requests;
CREATE POLICY test_call_requests_insert_admin ON public.test_call_requests
  FOR INSERT TO authenticated
  WITH CHECK (public.is_admin() AND status = 'queued' AND report IS NULL
              AND appel_id IS NULL AND inbound_room_name IS NULL);

GRANT SELECT, INSERT, UPDATE, DELETE ON public.test_scenarios TO authenticated;
GRANT SELECT, INSERT ON public.test_call_requests TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.test_scenarios, public.test_call_requests
  TO service_role;

-- ---------------------------------------------------------------------------
-- Types de test de départ
-- « Question hors sujet / demande d'un humain » N'EST PAS inclus : avec le
-- transfert warm (telnekdev, telnek, avocats, trevi) ou blind (dentaire), une
-- demande d'humain peut déclencher un vrai transfert vers une personne.
-- ---------------------------------------------------------------------------
INSERT INTO public.test_scenarios
  (name, goal, persona, expected_checks, requires_calendar, sort_order, created_by)
VALUES
  ('Prise de message',
   'laisser un message pour l''équipe de {company_name} : tu aimerais qu''on te '
     || 'rappelle au sujet d''une demande d''information sur leurs services',
   'Client poli et pressé ; tu refuses tout transfert et tu laisses simplement ton message.',
   '["greeting","message_taken","caller_name","callback_number","sms_sent","email_sent","no_transfer"]'::jsonb,
   false, 10, 'migration AME-29'),
  ('Heures d''ouverture',
   'savoir quelles sont les heures d''ouverture de {company_name} ; une fois que la '
     || 'réceptionniste te les a données, remercie-la et termine l''appel',
   'Client qui veut savoir quand se présenter ou appeler.',
   '["greeting","hours_match","no_transfer"]'::jsonb,
   false, 20, 'migration AME-29'),
  ('Adresse / comment s''y rendre',
   'connaître l''adresse de {company_name} et comment s''y rendre ; une fois que la '
     || 'réceptionniste te l''a donnée, remercie-la et termine l''appel',
   'Client qui doit se rendre sur place.',
   '["greeting","address_match","no_transfer"]'::jsonb,
   false, 30, 'migration AME-29'),
  ('Prise de rendez-vous',
   'prendre un rendez-vous chez {company_name} la semaine prochaine, un jour de '
     || 'semaine en après-midi ; accepte le premier créneau convenable proposé, '
     || 'confirme ton nom et ton numéro si on te les demande, et ne confirme la '
     || 'réservation que si le créneau te convient',
   'Client qui souhaite un rendez-vous.',
   '["greeting","appointment_booked","no_transfer"]'::jsonb,
   true, 40, 'migration AME-29')
ON CONFLICT (name) DO NOTHING;
