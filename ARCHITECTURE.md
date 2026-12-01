# Architecture

## Showcase data flow

Streamlit hosts the Command Centre and provisions its scoped operator launch invitation on loopback. FastAPI serves the display and two mobile portals, exchanges one-use invitations for expiring role grants, and streams SQLite projections with authenticated SSE. The caller portal reuses the existing browser LiveKit phone. Its join grant can create one microphone-only room. The LiveKit worker owns the opening disclosure, permission status, confirmed records and call state. The fictional browser experience collects messages after disclosure without requesting permission. The production-oriented setting and private SIP route require an explicit affirmative reply. The worker retains that state through service switches and finishes the closing audio before ending a confirmed call.

The existing SQLite call and message tables remain the source of truth. Confirmation writes one call and one message in a transaction. Inbox notifications use the confirmed message ID, allowing the subscriber and operator to recover current state by reconnecting. Role grants, live projections, measured browser audio levels and presentation commands use separate SQLite tables. Operator projections use final caller transcripts for evidence and are scoped to the selected fictional subscriber. Browser waveform samples are numeric levels, and the worker’s speech timing is a separate measurement.

The original turn-by-turn and offline paths remain available through the existing app and launcher.


In real-time mode, Streamlit embeds the phone while a named LiveKit AgentServer handles voice in a per-call WebRTC room. The agent replaces a failed provider session within that room and shares confirmed records and timing through SQLite. See the [real-time voice guide](LIVE_VOICE.md).

## Original turn-based workflow

**Browser → Streamlit → Gemini Live → Groq → offline → read-back → caller confirmation → inbox, SMS preview and operator dashboard.**

`providers/provider_manager.py` routes one request at a time. The active cloud provider stays selected until it fails. New automatic calls prefer Gemini when available. Explicit **Offline** uses the deterministic collector without API calls. Consent is checked before any caller content reaches either provider.

The app keeps a provider-independent agenda, collected fields and transcripts in Streamlit session state. Gemini receives recent turns as initial Live context, with the latest audio or text as realtime input. Groq receives the next prompt from the same agenda and uses the caller transcript for extraction. Each completed input and authoritative prompt is committed once. A known complete transcription is reused if a response fails. Partial provider audio is discarded. An untranscribed recording may be submitted sequentially to Groq only after Gemini fails and within the caller's original consent.

| Capability | Path |
|---|---|
| Native voice | Gemini Live returns transcriptions and PCM audio. If only audio is unavailable or the spoken line does not match the next prompt, play that prompt with device speech. |
| Alternate voice turn | Groq Whisper transcribes recorded speech. The configured LLM generates the next prompt and handles structured extraction. Browser speech is the default. |
| Optional hosted speech | Groq hosted TTS is opt-in. The English Orpheus default uses Troy. If hosted synthesis fails, the generated reply stays available and the browser can voice it without another LLM call. A safety refusal stays text-only. |
| Final fallback | Offline deterministic collection resumes at the next unanswered field. The original call ID, consent and answered fields remain available. |
| Draft and summary | Both cloud adapters can extract a validated draft. Structured extraction has its own circuit state so a text outage can leave healthy native voice available for the next call. The app enforces an exact read-back and explicit confirmation. |

## Breakers and telemetry

Each browser session has its own breaker and provider client state. The default opens after two consecutive transient failures, or immediately for authentication, rate limits, confirmed quota or unsupported models. Retry-After and Google RetryInfo can extend the cooldown. The internal cooldown starts at 60 seconds and backs off to 300 seconds. After expiry, Gemini voice recovery checks the Live handshake, and Groq or extraction recovery checks model access. A successful probe permits use again. Up to one retry is configurable for transient failures when no other cloud provider is immediately available. Invalid input, safety refusals and unclassified internal errors stop routing for that input.

System Health separates configured credentials from recent check results. Transition events contain timestamps, providers, categories and the simulation flag. Saved records retain that metadata without duplicating the transcript. Session storage is the default. Local SQLite atomically commits a confirmed message and its call ID, protecting against duplicate writes.

The browser records and plays finite turns. At a switch, the conversation can resume after the latest completed step. The app opens a bounded Gemini Live WebSocket per turn, reuses Gemini's HTTP client and the Groq HTTP session within the browser session, and opts out of parallel provider requests for a caller turn.
