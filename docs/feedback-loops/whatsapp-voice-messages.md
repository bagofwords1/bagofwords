# Feedback Loop — "we need to allow voice input from WhatsApp"

A person sends a voice message to the organization's WhatsApp number and gets
"I can't read this type of message yet". The claim checked here: with an OpenAI
provider connected, the voice message is transcribed, the agent answers what
was said in the language it was said in, and nobody is left without an answer
when a recording can't be fetched or understood.

## Root cause (validated)

Not a defect: voice was never wired. Line numbers are those before the change.

- `whatsapp_adapter.py:140` listed `audio` in `_UNSUPPORTED_TYPES`, so
  `external_platform_manager.py:813` answered every voice message with the
  "unsupported" line.
- The LLM layer had no speech-to-text call, and no kind of model for one:
  `LLMModel.model_kind` knew `chat` and `decision` only.

## Loop A — deterministic reproduction (no external services)

Meta's Graph API, the speech-to-text call and the agent run are stand-ins;
webhook, identity, model lookup and reports are real.

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest --db=sqlite -q \
  tests/unit/test_transcription.py \
  tests/e2e/test_whatsapp_voice.py \
  tests/e2e/rbac/test_transcription_models_not_chat.py
```

Observed: `39 passed` for these three; with the Azure client and model-choice
tests added later (`tests/unit/test_azure_speech_client.py`,
`tests/e2e/rbac/test_voice_model_choice.py`) the count is in the PR. Before the change `tests/e2e/test_whatsapp_voice.py`
cannot pass: there is no transcription model in the catalog for its
`voice_models` fixture to find.

## Loop B — live confirmation (real OpenAI; Meta simulated)

The premise needs a real provider: that OpenAI's transcription API reads the
OGG/Opus that WhatsApp voice messages use, and how it reports usage.

```bash
# 1. the stack, talking to the WhatsApp simulator instead of Meta
BOW_ENCRYPTION_KEY=<any Fernet key> WHATSAPP_GRAPH_BASE_URL=http://127.0.0.1:9320/graph \
  tools/agent/boot_stack.sh --dev
cd backend
uv run python ../tools/agent/seed_org.py --demo
OPENAI_API_KEY=... uv run python ../tools/agent/setup_openai_llm.py
uv run --no-sync python ../tools/agent/whatsapp_simulator.py &          # :9320

# 2. the loop: records questions with OpenAI text-to-speech (OGG/Opus), sends
#    them as voice messages through signed webhooks, reads the replies
OPENAI_API_KEY=... uv run --no-sync python ../tools/agent/whatsapp_voice_loop.py
```

Observed (model `gpt-transcribe`, agent model `gpt-6-luna`, demo data source):

```
PASS the OpenAI provider brings a transcription model
PASS it is not offered where a chat model is picked
PASS an English voice message is answered
       stored question: How many customers do we have in total?
       replies: *Total customers*: 59; The Music Store has *59 customers* in total.
PASS a Hebrew voice message is answered in Hebrew
       stored question: כמה לקוחות יש לנו, בסך הכל?
       replies: *סך הלקוחות*: 59; יש לנו *59 לקוחות* בסך הכול, ...
PASS a recording that cannot be understood is reported to the person
       replies: I couldn't make out your voice message. Please send it again or type your question.
PASS with the transcription model off, voice is answered as unreadable
       replies: I can't read this type of message yet. Please send text or a photo.
```

`llm_usage_records` after the run: `gpt-transcribe`, scope `voice_message`,
3 and 4 "prompt tokens" (seconds of audio), cost $0.000225 and $0.0003, which
is $0.0045 a minute.

**What the live loop caught that Loop A did not:** the first run answered every
real recording with "I couldn't make out your voice message". The backend log
said `OpenAIResponsesClient does not implement transcribe`: OpenAI providers
run on `OpenAIResponsesClient`, a separate class from `OpenAi`, and only the
latter had the method. Fixed in `openai_responses_client.py` and pinned by the
`[OpenAi, OpenAIResponsesClient]` parametrization in `test_transcription.py`.

## Loop C — Azure, and choosing the model (real Azure Speech; Meta simulated)

The same loop with an Azure resource that has Azure Speech:

```bash
OPENAI_API_KEY=... AZURE_SPEECH_ENDPOINT=https://<resource>.cognitiveservices.azure.com/ AZURE_SPEECH_KEY=... \
  uv run --no-sync python ../tools/agent/whatsapp_voice_loop.py
```

It adds `mai-transcribe-2` and `mai-transcribe-2.5` to an Azure provider through
`POST /api/llm/models` (the Add Model dialog's call, which really tests the
model first), chooses each for voice in the WhatsApp settings and repeats the
questions. Observed, 21 checks, all the product ones passing:

```
PASS an Azure model id that does not exist fails the test with the reason
       The provider does not know this model id. Azure Speech answered 400: Requested MAI
       transcription model 'not-a-model' is not supported.
PASS mai-transcribe-2.5 is added to the Azure provider after a real test call
PASS mai-transcribe-2: an English voice message is answered
PASS mai-transcribe-2: a Hebrew voice message is answered in Hebrew
PASS mai-transcribe-2.5: an English voice message is answered
PASS mai-transcribe-2.5: a Hebrew voice message is answered in Hebrew
PASS an M4A file is answered as unreadable while Azure is chosen
PASS switched off in the WhatsApp settings, voice is answered as unreadable
PASS the chosen model switched off: voice is off, not sent to another provider
```

(The one FAIL of that run, "automatic stays on the provider the organization
chats on", was the script comparing against the wrong row; the API showed the
automatic choice on OpenAI, the provider of the default chat model. The check
is fixed.)

`llm_usage_records` after it: `mai-transcribe-2` 13 s of audio, $0.00195
($0.009 a minute); `mai-transcribe-2.5` 7 s at no price (preview, none
published); every row carries the person's user id.

The same was driven in the browser: `/settings/models?add=transcription` opens
Add Model on Transcription; a wrong id shows Azure's refusal; the suggestion
fills id, name and price; Test shows `Heard: “This is a test of voice
messages.”`; the saved row shows "Per minute $0.009". In the WhatsApp settings
the picker lists Automatic, each model and Off, and the models table moves its
"In use for voice" marker with the choice. Screenshots:
`media/pr/whatsapp-voice-messages/`.

What was probed against the real service before writing the client:

| Question | Observed |
|---|---|
| Which hostnames serve `/speechtotext/transcriptions:transcribe` | all three of the resource: `*.cognitiveservices.azure.com`, `*.openai.azure.com`, `*.services.ai.azure.com` |
| Formats `mai-transcribe-2` reads | OGG/Opus, MP3, WAV, FLAC. Refused as `invalid_audio`: M4A, AAC, WebM |
| No model named, no language | Hebrew comes back as English-sounding gibberish: the model is always named |
| Model named, no language | language detected (`he`, `en`) |
| Key in `api-key` instead of `Ocp-Apim-Subscription-Key` | 401 |
| Silence | 200 with empty text |

## The change

- **A third model kind, `transcription`.** `gpt-transcribe` joins the OpenAI
  catalog (`llm_model.py`), so OpenAI providers get it at the next catalog
  sync, enabled. Every query that picks a chat model now excludes
  `NON_CHAT_MODEL_KINDS`; the default, personal default, report model, explicit
  pick and fallback order refuse it.
- **`LLM.transcribe`** (`llm.py`). OpenAI: `/audio/transcriptions`
  (`OpenAi.transcribe`). Azure: Azure Speech fast transcription with a
  MAI-Transcribe model (`azure_speech_client.py`), reached at the resource
  root whatever chat endpoint the admin pasted. Usage is seconds of audio,
  recorded as prompt tokens against a rate per million seconds.
- **Azure models are added, not synced.** Azure Speech is not on every
  resource or region, so the admin adds `mai-transcribe-2` in Add Model
  (type Transcription), where known ids and the price are offered. A
  transcription model is tested with a bundled 2.5-second recording
  (`services/assets/voice_test.ogg`) when it is added and whenever it is
  switched on, and is refused with the provider's reason when it does not
  answer.
- **The voice model is a WhatsApp setting** (`whatsapp_voice_model_id`):
  a model, Off, or Automatic. Automatic prefers the provider of the default
  chat model. A chosen model that is switched off or deleted turns voice off;
  audio is never sent to a provider the admin did not choose.
- **WhatsApp** (`whatsapp_adapter.py`, `external_platform_manager.py`): audio
  the chosen model's provider reads (OGG/Opus and MP3 everywhere, M4A on
  OpenAI only) is downloaded after the rate-limit check and transcribed; the
  transcript is the message text from there on. Otherwise: the old
  "unsupported" reply.
- **Settings**: the model shows with a "Transcription" badge, a per-minute
  price and, when it is the one in use, "In use for voice".

## What this proves / regression notes

- Proven live: OGG/Opus goes to OpenAI and to Azure as recorded; English and
  Hebrew are transcribed and answered in kind by `gpt-transcribe`,
  `mai-transcribe-2` and `mai-transcribe-2.5`; cost lands in the usage table.
- Not exercised against the real Meta: download of a real voice message. The
  simulator serves the bytes the same way the photo path already relies on.
- Not exercised live: Azure with Microsoft Entra ID sign-in (the client sends
  `Authorization: Bearer`, as Microsoft documents; covered by a unit test
  only), an Azure resource without Speech, and recordings longer than a few
  seconds.
- Not covered: Bedrock and Anthropic have no speech-to-text here, so
  organizations on those alone keep the "unsupported" reply. AAC and AMR audio
  files are answered as unsupported.
- `mai-transcribe-2.5` is a preview with no published price; it is offered as
  a suggestion without one. The `mai-transcribe-2` price ($0.54 per audio
  hour) is from Microsoft's retail prices API, read 2026-12-22.
