-- Felix Tabarnak, accent québécois, dans le sélecteur ElevenLabs.
INSERT INTO public.voices (provider, voice_key, display_label, tts_model, is_active, sort_order)
SELECT
  'elevenlabs',
  'RBhYSNMNu6b2CGZ9Fn1M',
  'Felix Tabarnak – Confiant et spirituel, accent québécois',
  'eleven_multilingual_v2',
  true,
  50
WHERE NOT EXISTS (
  SELECT 1
  FROM public.voices
  WHERE provider = 'elevenlabs'
    AND voice_key = 'RBhYSNMNu6b2CGZ9Fn1M'
);
