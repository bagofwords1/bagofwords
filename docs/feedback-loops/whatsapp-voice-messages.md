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

Observed: `39 passed`. Before the change `tests/e2e/test_whatsapp_voice.py`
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

## The change

- **A third model kind, `transcription`.** `gpt-transcribe` joins the OpenAI
  catalog (`llm_model.py`), so preset OpenAI providers get it at the next
  catalog sync, enabled. Every query that picks a chat model now excludes
  `NON_CHAT_MODEL_KINDS`; the default, personal default, report model, explicit
  pick and fallback order refuse it.
- **`LLM.transcribe`** (`llm.py`) over `OpenAi.transcribe`
  (`/audio/transcriptions`). Usage is seconds of audio, recorded as prompt
  tokens against a rate of $75 per million seconds.
- **WhatsApp** (`whatsapp_adapter.py`, `external_platform_manager.py`): audio
  in a format the API reads (OGG/Opus, MP3, M4A) is downloaded after the
  rate-limit check and transcribed; the transcript is the message text from
  there on. No enabled transcription model: the old "unsupported" reply.
- **Settings**: the model shows with a "Transcription" badge and a per-minute
  price, without the chat-only controls. Turning it off turns voice off.

## What this proves / regression notes

- Proven live: OGG/Opus goes to OpenAI as recorded; English and Hebrew are
  transcribed and answered in kind; cost lands in the usage table.
- Not exercised against the real Meta: download of a real voice message. The
  simulator serves the bytes the same way the photo path already relies on.
- Not covered: Azure, Bedrock and Anthropic have no transcription model in the
  catalog, so organizations on those alone keep the "unsupported" reply. AAC
  and AMR audio files are answered as unsupported (the API does not read them).
- Related suites re-run with the change: 466 passed, 5 skipped (WhatsApp
  adapter, webhook, photos, multi-number, reply signals; LLM providers, model
  RBAC, group defaults, image models).
