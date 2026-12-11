// outbound-dispatch — lance les appels sortants d'Amélie (AME-10).
//
// Appelée par :
//   - pg_cron chaque minute : body {"mode":"run"} -> outbound_enqueue_due() puis
//     réservation des appels dus ;
//   - telnek-config (« Appeler maintenant ») : body {"call_id":"<uuid>"} -> lance
//     seulement cet appel s'il passe les barrières serveur.
// Authentification : en-tête x-outbound-token == secret OUTBOUND_DISPATCH_TOKEN
// (déployer avec verify_jwt = false). Les secrets LiveKit restent ici, jamais
// dans telnek-config.
//
// Secrets requis (supabase secrets set …) : LIVEKIT_URL, LIVEKIT_API_KEY,
// LIVEKIT_API_SECRET, OUTBOUND_DISPATCH_TOKEN ; optionnel OUTBOUND_AGENT_NAME
// (défaut « amelie-outbound »). SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY sont
// fournis par Supabase.
import { createClient } from 'npm:@supabase/supabase-js@2'
import { AgentDispatchClient, RoomServiceClient, SipClient } from 'npm:livekit-server-sdk@2'

const supabase = createClient(
  Deno.env.get('SUPABASE_URL')!,
  Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
)

const LK_URL = (Deno.env.get('LIVEKIT_URL') ?? '').replace(/^wss:/, 'https:')
const LK_KEY = Deno.env.get('LIVEKIT_API_KEY') ?? ''
const LK_SECRET = Deno.env.get('LIVEKIT_API_SECRET') ?? ''
const AGENT_NAME = Deno.env.get('OUTBOUND_AGENT_NAME') ?? 'amelie-outbound'
const TOKEN = Deno.env.get('OUTBOUND_DISPATCH_TOKEN') ?? ''

const RINGING_TIMEOUT_S = 30
const MAX_CALL_DURATION_S = 300
const MAX_PER_RUN = 5

type Claimed = {
  id: string
  client_id: string
  to_number: string
  call_type: string
  purpose: string
  attempt: number
  trigger: string
  trunk_id: string
  caller_id: string
  company_name: string | null
  agent_name: string
  language: string
  recipient_name: string | null
  leave_voicemail: boolean
}

function timingSafeEqual(a: string, b: string): boolean {
  if (!a || !b || a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return diff === 0
}

async function event(callId: string, name: string, data: Record<string, unknown> = {}) {
  const { error } = await supabase.rpc('outbound_call_event', {
    p_call_id: callId,
    p_event: name,
    p_data: data,
  })
  if (error) console.error(`outbound_call_event ${name} ${callId}: ${error.message}`)
}

// Numéros autorisés par trunk (le numéro affiché doit appartenir au trunk).
async function trunkNumbers(sip: SipClient): Promise<Map<string, string[]>> {
  const map = new Map<string, string[]>()
  const trunks = await sip.listSipOutboundTrunk()
  for (const t of trunks) map.set(t.sipTrunkId, [...(t.numbers ?? [])])
  return map
}

async function launch(
  call: Claimed,
  lk: { rooms: RoomServiceClient; dispatch: AgentDispatchClient },
  trunks: Map<string, string[]>,
) {
  const numbers = trunks.get(call.trunk_id)
  if (!numbers) {
    await event(call.id, 'blocked', { reason: 'trunk_not_found' })
    return { id: call.id, result: 'blocked', reason: 'trunk_not_found' }
  }
  if (!numbers.includes(call.caller_id)) {
    await event(call.id, 'blocked', { reason: 'caller_id_not_on_trunk' })
    return { id: call.id, result: 'blocked', reason: 'caller_id_not_on_trunk' }
  }

  // Suffixe « -human-agent » : l'agent entrant de production (dispatch auto) ignore
  // ces rooms ; seul l'agent nommé (dispatch explicite) y entre.
  const roomName = `outbound-${call.id.slice(0, 8)}-${Date.now()}-human-agent`
  const metadata = {
    mode: 'outbound',
    outbound_call_id: call.id,
    client_id: call.client_id,
    to_number: call.to_number,
    purpose: call.purpose,
    call_type: call.call_type,
    agent_name: call.agent_name,
    company_name: call.company_name ?? undefined,
    language: call.language,
    leave_voicemail: call.leave_voicemail,
    dial: {
      sip_trunk_id: call.trunk_id,
      from_number: call.caller_id,
      ringing_timeout_s: RINGING_TIMEOUT_S,
      max_call_duration_s: MAX_CALL_DURATION_S,
    },
  }
  try {
    await lk.rooms.createRoom({ name: roomName, emptyTimeout: 120, departureTimeout: 10 })
    const d = await lk.dispatch.createDispatch(roomName, AGENT_NAME, {
      metadata: JSON.stringify(metadata),
    })
    await event(call.id, 'dispatched', { room_name: roomName, dispatch_id: d.id })
    return { id: call.id, result: 'dispatched', room: roomName }
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e)
    await event(call.id, 'failed', { outcome: 'dispatch_failed', error: msg.slice(0, 300) })
    try {
      await lk.rooms.deleteRoom(roomName)
    } catch {
      // room absente : rien à faire
    }
    return { id: call.id, result: 'failed', error: msg.slice(0, 120) }
  }
}

Deno.serve(async (req: Request) => {
  if (req.method !== 'POST') return new Response('method not allowed', { status: 405 })
  if (!timingSafeEqual(req.headers.get('x-outbound-token') ?? '', TOKEN)) {
    return new Response('unauthorized', { status: 401 })
  }
  if (!LK_URL || !LK_KEY || !LK_SECRET) {
    return Response.json({ ok: false, error: 'livekit_not_configured' }, { status: 500 })
  }

  let body: { mode?: string; call_id?: string } = {}
  try {
    body = await req.json()
  } catch {
    body = {}
  }

  const summary: Record<string, unknown> = { enqueued: 0, launched: [] as unknown[] }
  try {
    if (body.mode === 'run') {
      const { data, error } = await supabase.rpc('outbound_enqueue_due')
      if (error) throw error
      summary.enqueued = data
    }
    const onlyId = body.call_id && /^[0-9a-f-]{36}$/i.test(body.call_id) ? body.call_id : null
    if (!onlyId && body.mode !== 'run') {
      return Response.json({ ok: false, error: 'bad_request' }, { status: 400 })
    }
    const { data: claimed, error } = await supabase.rpc('outbound_claim_due', {
      p_limit: onlyId ? 1 : MAX_PER_RUN,
      p_only_id: onlyId,
    })
    if (error) throw error
    const calls = (claimed ?? []) as Claimed[]
    if (calls.length) {
      const lk = {
        rooms: new RoomServiceClient(LK_URL, LK_KEY, LK_SECRET),
        dispatch: new AgentDispatchClient(LK_URL, LK_KEY, LK_SECRET),
      }
      const trunks = await trunkNumbers(new SipClient(LK_URL, LK_KEY, LK_SECRET))
      for (const call of calls) {
        ;(summary.launched as unknown[]).push(await launch(call, lk, trunks))
      }
    }
    if (onlyId && !calls.length) {
      // Pas lancé : bloqué par une barrière (heures, consentement…) ou déjà pris.
      const { data: row } = await supabase
        .from('outbound_calls')
        .select('status, blocked_reason')
        .eq('id', onlyId)
        .maybeSingle()
      summary.not_launched = row ?? { status: 'unknown' }
    }
    return Response.json({ ok: true, ...summary })
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e)
    console.error(`outbound-dispatch: ${msg}`)
    return Response.json({ ok: false, error: msg.slice(0, 200), ...summary }, { status: 500 })
  }
})
