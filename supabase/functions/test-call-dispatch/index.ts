// test-call-dispatch — lance un appel test automatisé d'Amélie par « Rex » (AME-29).
//
// Appelée par telnek-config (page « Appels test », admin) : body {"request_id":"<uuid>"}
// après l'insertion d'une ligne test_call_requests (status = queued).
// Authentification : en-tête x-test-call-token == secret TEST_CALL_DISPATCH_TOKEN
// (déployer avec verify_jwt = false). Les secrets LiveKit restent ici.
//
// La fonction :
//   1. réserve la demande (queued -> dialing, une seule fois) ;
//   2. vérifie les barrières : trunk de TEST configuré, différent de tous les trunks
//      de production (clients.outbound_sip_trunk_id + liste fixe), présent dans
//      LiveKit, numéro affiché autorisé par ce trunk, numéro composé = numéro
//      Amélie d'un client (jamais un numéro arbitraire) ;
//   3. crée la room « testcall-…-human-agent » et la dispatch explicite de l'agent
//      (le MÊME agent qu'Amélie, défaut « amelie ») avec la metadata
//      {"role": "test_caller", ...}.
// Le participant SIP est créé par l'agent lui-même, via le trunk de test, dès qu'il
// est dans la room (bloc « dial » de la metadata, comme outbound-dispatch / AME-10) :
// ainsi Rex écoute déjà quand Amélie décroche et dit bonjour.
//
// Secrets requis (supabase secrets set …) : LIVEKIT_URL, LIVEKIT_API_KEY,
// LIVEKIT_API_SECRET, TEST_CALL_DISPATCH_TOKEN, TEST_OUTBOUND_TRUNK_ID ; optionnels
// TEST_CALLER_ID (défaut +15149474976) et TEST_CALLER_AGENT_NAME (défaut « amelie »).
import { createClient } from 'npm:@supabase/supabase-js@2'
import { AgentDispatchClient, RoomServiceClient, SipClient } from 'npm:livekit-server-sdk@2'

const supabase = createClient(
  Deno.env.get('SUPABASE_URL')!,
  Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
)

const LK_URL = (Deno.env.get('LIVEKIT_URL') ?? '').replace(/^wss:/, 'https:')
const LK_KEY = Deno.env.get('LIVEKIT_API_KEY') ?? ''
const LK_SECRET = Deno.env.get('LIVEKIT_API_SECRET') ?? ''
const TOKEN = Deno.env.get('TEST_CALL_DISPATCH_TOKEN') ?? ''
const TEST_TRUNK_ID = Deno.env.get('TEST_OUTBOUND_TRUNK_ID') ?? ''
const CALLER_ID = Deno.env.get('TEST_CALLER_ID') ?? '+15149474976'
const AGENT_NAME = Deno.env.get('TEST_CALLER_AGENT_NAME') ?? 'amelie'

const RINGING_TIMEOUT_S = 30
// Trunks sortants de production : jamais pour un appel test (en plus de ceux des clients).
const PRODUCTION_TRUNK_IDS = ['ST_zSQGQo5skXXu']
const CHECK_KEYS = [
  'greeting',
  'message_taken',
  'caller_name',
  'callback_number',
  'sms_sent',
  'email_sent',
  'hours_match',
  'address_match',
  'appointment_booked',
  'no_transfer',
]
// Secteur d'activité par client (donné à Rex, jamais les réponses vérifiées).
const CLIENT_SECTORS: Record<string, string> = {
  avocats: "un cabinet d'avocats",
  cloudli: 'une entreprise de télécommunications',
  cloudlius: 'une entreprise de télécommunications',
  dentaire: 'une clinique dentaire',
  electriciens: 'un entrepreneur en électricité',
  pizza: 'une pizzéria',
  taxilaval: 'une coopérative de taxis',
  telnek: "une entreprise de services de centre d'appels",
  telnekdev: "une entreprise de services de centre d'appels",
  trevi: 'un commerce de piscines',
}
const VOICES = ['rex', 'sal', 'leo', 'ara', 'eve']

// Type de test générique (sans client) : le client vient de la demande.
type Scenario = {
  id: string
  name: string
  requires_calendar: boolean
  persona_name: string
  persona_phone: string
  goal: string
  persona: string
  expected_checks: unknown
  voice: string
  max_duration_s: number
  active: boolean
}

type TestRequest = { id: string; client_id: string; scenario_id: string; test_scenarios: Scenario }

function timingSafeEqual(a: string, b: string): boolean {
  if (!a || !b || a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return diff === 0
}

function e164(num: string | null | undefined): string {
  const digits = String(num ?? '').replace(/\D/g, '')
  if (!digits) return ''
  return '+' + (digits.length === 10 ? '1' + digits : digits)
}

async function fail(id: string, error: string, extra: Record<string, unknown> = {}) {
  await supabase
    .from('test_call_requests')
    .update({ status: 'failed', error, ended_at: new Date().toISOString(), ...extra })
    .eq('id', id)
  return Response.json({ ok: false, request_id: id, error }, { status: 200 })
}

Deno.serve(async (r: Request) => {
  if (r.method !== 'POST') return new Response('method not allowed', { status: 405 })
  if (!timingSafeEqual(r.headers.get('x-test-call-token') ?? '', TOKEN)) {
    return new Response('unauthorized', { status: 401 })
  }
  if (!LK_URL || !LK_KEY || !LK_SECRET) {
    return Response.json({ ok: false, error: 'livekit_not_configured' }, { status: 500 })
  }

  let body: { request_id?: string } = {}
  try {
    body = await r.json()
  } catch {
    body = {}
  }
  const id = body.request_id && /^[0-9a-f-]{36}$/i.test(body.request_id) ? body.request_id : null
  if (!id) return Response.json({ ok: false, error: 'bad_request' }, { status: 400 })

  // 1. Réservation atomique : seule une demande « queued » passe à « dialing ».
  const { data: claimed, error: claimError } = await supabase
    .from('test_call_requests')
    .update({ status: 'dialing', dialing_at: new Date().toISOString() })
    .eq('id', id)
    .eq('status', 'queued')
    .select('id, client_id, scenario_id, test_scenarios(*)')
    .maybeSingle()
  if (claimError) {
    return Response.json({ ok: false, error: claimError.message.slice(0, 200) }, { status: 500 })
  }
  if (!claimed) return Response.json({ ok: false, request_id: id, error: 'not_queued' })
  const request = claimed as unknown as TestRequest
  const sc = request.test_scenarios
  if (!sc || !sc.active) return await fail(id, 'scenario_inactive')

  // 2. Barrières.
  if (!TEST_TRUNK_ID) return await fail(id, 'missing_test_trunk')
  const { data: clients, error: cErr } = await supabase
    .from('clients')
    .select('id, company_name, callee_number, agent_name, outbound_sip_trunk_id, active')
  if (cErr) return await fail(id, 'clients_unavailable')
  const prodTrunks = new Set([
    ...PRODUCTION_TRUNK_IDS,
    ...(clients ?? []).map((c) => c.outbound_sip_trunk_id).filter(Boolean),
  ])
  if (prodTrunks.has(TEST_TRUNK_ID)) return await fail(id, 'production_trunk_refused')
  const client = (clients ?? []).find((c) => c.id === request.client_id)
  if (!client) return await fail(id, 'client_not_found')
  if (client.active === false) return await fail(id, 'client_inactive')
  // Le numéro composé est TOUJOURS le numéro Amélie du client choisi.
  const target = e164(client.callee_number)
  if (!target) return await fail(id, 'client_without_amelie_number')
  if (sc.requires_calendar) {
    const { data: cal } = await supabase
      .from('clients')
      .select('google_refresh_token')
      .eq('id', request.client_id)
      .maybeSingle()
    if (!cal?.google_refresh_token) return await fail(id, 'calendar_required')
  }

  const sip = new SipClient(LK_URL, LK_KEY, LK_SECRET)
  const trunk = (await sip.listSipOutboundTrunk()).find((t) => t.sipTrunkId === TEST_TRUNK_ID)
  if (!trunk) return await fail(id, 'test_trunk_not_found')
  const trunkNumbers = [...(trunk.numbers ?? [])]
  if (trunkNumbers.length && !trunkNumbers.includes(CALLER_ID)) {
    return await fail(id, 'caller_id_not_on_trunk')
  }

  // 3. Room + dispatch (l'agent compose lui-même via le trunk de test).
  const checks = Array.isArray(sc.expected_checks)
    ? (sc.expected_checks as unknown[]).map(String).filter((k) => CHECK_KEYS.includes(k))
    : CHECK_KEYS
  const roomName = `testcall-${id.slice(0, 8)}-${Date.now()}-human-agent`
  const metadata = {
    role: 'test_caller',
    request_id: id,
    scenario_id: sc.id,
    scenario_name: sc.name,
    client_id: request.client_id,
    target_number: target,
    company_name: client.company_name ?? undefined,
    sector: CLIENT_SECTORS[request.client_id] ?? 'une entreprise',
    agent_name: client.agent_name || 'Amélie',
    persona_name: sc.persona_name,
    persona_phone: e164(sc.persona_phone) || CALLER_ID,
    goal: sc.goal,
    persona: sc.persona,
    expected_checks: checks.length ? checks : CHECK_KEYS,
    voice: VOICES.includes(sc.voice) ? sc.voice : 'rex',
    max_duration_s: Math.min(600, Math.max(30, Number(sc.max_duration_s) || 180)),
    dial: {
      sip_trunk_id: TEST_TRUNK_ID,
      from_number: CALLER_ID,
      ringing_timeout_s: RINGING_TIMEOUT_S,
    },
  }
  const rooms = new RoomServiceClient(LK_URL, LK_KEY, LK_SECRET)
  try {
    await rooms.createRoom({ name: roomName, emptyTimeout: 120, departureTimeout: 10 })
    const dispatch = new AgentDispatchClient(LK_URL, LK_KEY, LK_SECRET)
    const d = await dispatch.createDispatch(roomName, AGENT_NAME, {
      metadata: JSON.stringify(metadata),
    })
    await supabase
      .from('test_call_requests')
      .update({ livekit_room_name: roomName, livekit_dispatch_id: d.id })
      .eq('id', id)
    return Response.json({ ok: true, request_id: id, room: roomName, dispatch_id: d.id })
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e)
    try {
      await rooms.deleteRoom(roomName)
    } catch {
      // room absente : rien à faire
    }
    return await fail(id, 'dispatch_failed: ' + msg.slice(0, 200), { livekit_room_name: roomName })
  }
})
