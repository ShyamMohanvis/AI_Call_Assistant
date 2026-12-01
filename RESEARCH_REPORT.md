# Provider and platform research

Research checked on 27 November 2026. Public documentation supports the defaults below. Actual endpoint/model access depends on account entitlement. Authenticated catalogues listed all configured model IDs. See the verification report for the separate generation results.

| Capability | Documented default | Runtime decision |
|---|---|---|
| Gemini native audio | `gemini-3.8-live` | WebSocket per turn with native voice and input/output transcriptions. The SDK seeds up to 20 recent turns as initial history. Realtime text uses `send_realtime_input`. |
| Gemini extraction | `gemini-3.8-flash` | Server-side JSON extraction and Pydantic validation. |
| Groq speech recognition | `whisper-large-v3-turbo` | Short 16 kHz mono WAV. English is specified for the demonstration. |
| Groq conversation | `openai/gpt-oss-20b` | HTTPS chat with limited response size, low reasoning effort and separate JSON extraction on review. |
| Groq speech synthesis | Orpheus English is listed as `canopylabs/orpheus-v1-english` | Browser speech is the default. Hosted Orpheus is opt-in with a supported English voice such as Troy. During account verification, Groq returned a model-terms requirement, so hosted audio generation was not verified. |

Model references. [Gemini 3.8 Live](https://aistudio.google.com/docs/models/gemini-3.8-live) · [Gemini 3.8 Flash](https://aistudio.google.com/docs/models/gemini-3.8-flash) · [Gemini Live SDK quickstart](https://aistudio.google.com/docs/live-api/get-started-sdk) · [Groq model catalogue](https://console.groq.com/docs/models) · [Groq STT](https://console.groq.com/docs/speech-to-text) · [Groq TTS](https://console.groq.com/docs/text-to-speech)

## Free-tier and limits

Google’s model pages list free-tier input and output for the selected Gemini defaults. Gemini quota is project- and tier-dependent. Check active limits in Google AI Studio and confirm regional access before the presentation. Groq’s published free-plan table lists GPT-OSS 20B at 30 requests/minute, 1,000 requests/day, 8,000 tokens/minute and 200,000 tokens/day. It lists Whisper Large v3 Turbo at 20 requests/minute, 2,000 requests/day, 7,200 audio seconds/hour and 28,800 audio seconds/day. Account settings and provider updates can change availability. No paid services were activated for this implementation. [Gemini limits](https://aistudio.google.com/docs/rate-limits) · [Groq limits](https://console.groq.com/docs/rate-limits)

## Audio and streaming

Gemini accepts raw 16-bit little-endian PCM, with 16 kHz used for demo input and 24 kHz for native output. Its Live API supports continuous streaming, VAD and interruption events. Streamlit’s native recorder delivers a WAV when the caller stops. The implemented adapter sends bounded PCM chunks with explicit activity signals, receives audio and transcripts, wraps output as WAV and closes the connection. Session history is separate from model policy and replayed on each turn. Groq exposes STT upload and LLM streaming. The demo collects a compact prompt before playback and uses strict JSON Schema for GPT-OSS structured extraction. [Groq structured outputs](https://console.groq.com/docs/structured-outputs)

WebRTC would supply live frames and playback queues but adds ICE, STUN/TURN and disconnect handling on hosted deployments. LiveKit Agents could manage realtime interruptions and media lifecycles in a separate service and connect to a future approved SIP gateway. A custom browser component would need secure credential mediation, media lifecycle handling and new hosted tests. The MVP keeps the native recorder and exposes measurable waiting and playback states. [Gemini Live capabilities](https://aistudio.google.com/docs/live-api/capabilities) · [streamlit-webrtc](https://github.com/whitphx/streamlit-webrtc) · [LiveKit Agents](https://github.com/livekit/agents) · [Streamlit recorder](https://docs.streamlit.io/develop/api-reference/widgets/st.audio_input)

## Deployment compatibility and commercial terms

The tested Windows environment uses Python 3.12 with Streamlit 1.67.0, google-genai 2.34.0, Requests 2.34.2, Pandas 3.1.1 and Pydantic 2.14.4. Browser recording requires localhost or HTTPS plus browser permission. The Groq adapter uses its documented HTTP API through Requests. The official Groq SDK is an alternative, with no extra dependency required for the existing routes. Deployment uses the same Streamlit entry point and requirements. Actual Community Cloud microphone and session behavior still need a restricted deployment check. [Streamlit](https://github.com/streamlit/streamlit) · [Google Gen AI SDK](https://github.com/googleapis/python-genai) · [Groq Python SDK](https://github.com/groq/groq-python) · [Community Cloud](https://docs.streamlit.io/deploy/streamlit-community-cloud)

Streamlit, Google Gen AI SDK, Groq Python SDK and LiveKit Agents use Apache-2.0. streamlit-webrtc uses MIT. Both software licenses permit commercial use subject to their conditions. LiveKit’s turn detection models have a separate license. Hosted AI use is governed by separate provider agreements, model terms, regional access and data-use conditions. Check each before a commercial pilot, especially data handling on free tiers. [Google API terms](https://aistudio.google.com/docs/terms) · [Groq service and model terms](https://console.groq.com/docs/legal)

## Endpoint verification

Use `preflight.bat --online` or **System health → Run Preflight Checks**. Gemini requests each configured model by ID through the SDK. Groq checks the authenticated `/openai/v1/models` catalogue against the configured chat and transcription IDs. Listing does not exercise the Live WebSocket or verify generation. Complete the microphone and playback workflow in [Presentation](PRESENTATION.md) to verify that separately.

A real Gemini text REST request with an eight-second deadline returned a server validation message requiring at least ten seconds. The demo uses a separate 12-second default for REST extraction and routes to Groq when it times out. The native Live request budget stays independent.
