# Showcase live test report

**28 November 2026 · Windows · local LiveKit · Chrome**

Both provider credentials were configured in the ignored local `.env`. The showcase was launched with `run-showcase.bat --local-livekit data\voice-test\livekit-server.exe`. LiveKit, the worker, Streamlit, the token gateway and the operator/mobile gateway ran on loopback.

| Check | Result |
| --- | --- |
| Account preflight | `preflight-showcase.bat --online --speech` passed. Gemini's authenticated Live audio handshake succeeded with explicit `v1beta`. Groq listed Whisper, GPT-OSS and English Orpheus, and generated a WAV containing 1.68 s of PCM. The initial Orpheus terms restriction cleared before the final preflight. |
| Command Centre and QR | Chrome fullscreen worked. Both QR images decoded to their exact role-scoped URLs. Separate operator, caller and subscriber browser contexts connected on this computer. |
| Gemini Live conversation | Prerecorded fictional caller speech was fed through Chrome's media track, local LiveKit and the genuine hosted model. Gemini returned live voice and transcription. The app accepted verbal consent, captured the message, read it back, saved the confirmed record, and updated subscriber and operator views without a refresh. The first delivery test misheard the name Akua once. |
| Groq direct provider calls | Genuine hosted Whisper recognized the test recording, GPT-OSS replied, and Orpheus generated 3.44 s of decoded audio. Observed stages were 0.681 s for STT, 2.709 s for chat, and 1.959 s for audio. The measured serial HTTP chain took 5.350 s. |
| Groq direct browser call | Real Groq STT, GPT-OSS and Orpheus carried a separate call through consent, conversation, readback and delivery. Browser audio-level estimates on individual turns were 1.27 s and 2.48 s. The first run inferred a callback from a delivery deadline. After the repair, a fresh hosted Groq browser call read back and saved the delivery with callback unspecified. Groq asked for consent a second time on that run even though the app had already accepted the first verbal affirmation. |
| In-call failover and continuity | Injected the labeled Gemini failure after hosted consent and message capture. The worker switched to hosted Groq, retained the same call ID, consent and completed turns, and started backup playout 2.594 s after the switch. The operator browser displayed the playout event 3.356 s after the trigger. The Groq readback matched the retained draft. |
| Confirmed delivery after switching | Spoken confirmation in Groq produced one saved call and one subscriber notification. The subscriber notification and confirmed Command Centre state were observed 3.443 s from the start of the confirmation clip, including the clip itself. Carrier SMS remained a preview. |
| Regression | The requested 75 tests passed. The final combined run passed 89 tests, including three callback-grounding cases. |

## Timing and remaining device checks

Observed end of prerecorded caller audio to browser **Speaking** status was 0.66–2.60 s across successful Gemini turns. This is UI timing rather than measured speaker sound. The caller browser displayed a separate 1.68 s audio-level estimate for one Gemini turn. The final direct Groq review showed 0.92 s from detected caller speech end to worker playout after confirmation. Failover timing above measures worker playout. The hosted paths used live provider requests throughout. Only the incoming audio source and the outage trigger were controlled for repeatability.

Physical microphone and speaker audibility, accent quality, and QR scanning on a separate phone need a manual check. The configured links use loopback. Separate-phone use requires the private HTTPS and reachable LiveKit setup described in the [presentation guide](PRESENTATION_GUIDE.md).

## Repairs from this rehearsal

- Explicitly configured the working Gemini Live API version in both preflight and the worker.
- Built a fixed spoken consent disclosure and wait for the completed notice before arming consent. This avoids relying on a generated greeting to preserve the disclosure wording.
- Recorded worker timing at playback from the detected end of the caller turn. Removed the prior estimate from the finalized conversation item.
- Counted decoded Groq WAV data rather than the placeholder frame count in its streaming header.
- Bound the local worker health endpoint to an ephemeral loopback port and added `--reuse-web-build` for Python-only restarts when an existing Vite build is available.

- Added a callback check based on caller language so a delivery deadline alone cannot turn into a callback request.
