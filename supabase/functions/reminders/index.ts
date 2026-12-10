import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'
import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'

const supabase = createClient(
  Deno.env.get('SUPABASE_URL')!,
  Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!
)

const twilioSid = Deno.env.get('TWILIO_ACCOUNT_SID')
const twilioToken = Deno.env.get('TWILIO_AUTH_TOKEN')
const fromNumber = Deno.env.get('TWILIO_FROM_NUMBER')

// Date/heure du RDV en français, fuseau America/Toronto (et non UTC)
function formatRdvDate(iso: string): string {
  return new Date(iso).toLocaleString('fr-CA', {
    timeZone: 'America/Toronto',
    dateStyle: 'full',
    timeStyle: 'short',
  })
}

serve(async () => {
  const debug = { found: 0, sent: 0, errors: [], rdvs: [] }

  try {
    const now = new Date()
    const in26h = new Date(now.getTime() + 26 * 60 * 60 * 1000)

    // JOIN avec la table clients pour récupérer company_name
    const { data: rdvs, error } = await supabase
      .from('appels')
      .select(`
        id,
        appointment_start,
        appointment_name,
        appointment_number,
        clients!inner(company_name)
      `)
      .eq('appointment_booked', true)
      .is('reminder_sent', false)
      .not('appointment_cancelled', 'is', true)
      .not('appointment_confirmed', 'is', true)
      .gte('appointment_start', now.toISOString())
      .lte('appointment_start', in26h.toISOString())

    if (error) throw error

    debug.found = rdvs?.length || 0
    debug.rdvs = rdvs?.map(r => ({
      id: r.id,
      start: r.appointment_start,
      name: r.appointment_name,
      company: r.clients?.company_name
    })) || []

    for (const rdv of rdvs || []) {
      try {
        const company = rdv.clients?.company_name || 'Telnek Développement'
        const message = `🔔 RAPPEL : Votre RDV chez ${company} est bientôt (${formatRdvDate(rdv.appointment_start)}). Confirmer ? OUI | Annuler ? NON`

        const res = await fetch(`https://api.twilio.com/2010-04-01/Accounts/${twilioSid}/Messages.json`, {
          method: 'POST',
          headers: { 'Authorization': 'Basic ' + btoa(`${twilioSid}:${twilioToken}`) },
          body: new URLSearchParams({
            To: rdv.appointment_number?.startsWith('+') ? rdv.appointment_number : `+1${rdv.appointment_number}`,
            From: fromNumber,
            Body: message
          })
        })

        if (res.ok) {
          debug.sent++
          await supabase.from('appels').update({ reminder_sent: true }).eq('id', rdv.id)
        } else {
          debug.errors.push(`Twilio error for ${rdv.appointment_number}`)
        }
      } catch (e) {
        debug.errors.push(e.message)
      }
    }
  } catch (e) {
    debug.errors.push(e.message)
  }

  return new Response(JSON.stringify(debug, null, 2), {
    headers: { 'Content-Type': 'application/json' }
  })
})