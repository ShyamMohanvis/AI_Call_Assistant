# Known limitations

## Showcase limits

- The current account passed authenticated Gemini and Groq preflight checks, including a Groq Orpheus WAV. The release test report distinguishes hosted WebRTC with prerecorded caller input from human and physical-device checks.
- Gemini native audio infers its language. The worker applies English instructions and checks the completed caption before playout. That check catches non-Latin scripts and common romanised Hindi phrases. English-only behaviour for other Latin-script languages still depends on the provider following its instructions. Groq checks the spoken language separately because English-mode Whisper can translate Hindi into plausible English text.
- If Groq hosted speech fails, the browser can read the terminal announcement and the presenter can continue in the offline workspace. The announcement does not resume the conversation or produce SIP audio. The fixed disclosure is a bundled notice, and measurements of hosted response use subsequent replies.
- Cross-device coverage used three separate Chrome sessions on one machine. Physical phone scanning, private HTTPS routing to handsets, and the Asterisk and Linphone sequence require venue hardware and trusted network access.
- The operator waveform displays measured browser levels when a showcase caller is connected. SIP calls currently show the transcript and worker call state. The subscriber brief uses the device’s English speech synthesizer and varies with its available voices.
- Subscriber updates are in-app. Carrier SMS is a preview. Browser waveform timing, worker playout timing and independent microphone-to-speaker timing are distinct measurements.
- The local FastAPI database and single-host Streamlit instance are intended for a small rehearsal. Calls, failover and transcript evidence depend on the active provider. A full room restart ends the call, while temporary browser reconnects can resume it. A new caller invitation is required after the existing session has used its room grant.


For the real-time implementation and its verification limits, see the [real-time voice guide](LIVE_VOICE.md) and [test report](VOICE_TEST_REPORT.md).

## Original demonstration limits

- The interface records, submits and plays complete turns. Gemini streams data to the server, and the app commits only completed turns. Switching services can add a pause. Continuous audio, carrier-grade interruption handling and barge-in are future work.
- During credentialed verification Gemini Live accepted typed and synthetic recorded input and returned native speech. Its separate Gemini text extraction endpoint returned transient service errors or timeouts. Automatic extraction switched to Groq and produced a validated draft during the rehearsal.
- Groq Whisper, GPT-OSS conversation and structured extraction were verified with the supplied account. Groq Orpheus hosted speech requires an account administrator to accept model terms. Device speech remains the default. Human-audible playback and a physical microphone on the presentation device still need a local rehearsal.
- An unfinished turn with no usable transcription needs the caller to type that reply if both services fail. Completed answers and earlier turns remain. Heuristics cover common English caller replies, and the editable read-back handles ambiguous wording and corrections.
- Provider health and breaker state are browser-session-local. There is no shared circuit state across operator seats. Disconnection discards the in-progress call.
- Carrier identity, routing conditions, provisioning and SMS are simulated. There is no telecom carrier partnership, live carrier connection or production login. Community Cloud and 20-call concurrency remain untested.

## Demo release freeze — unresolved edge cases for future development

- **Groq Orpheus daily quota (429)**: Groq hosted Orpheus TTS (`canopylabs/orpheus-v1-english`, voice `hannah`) can hit daily rate limits during extended testing, triggering automatic server-side recovery using the verified Windows female voice (`Microsoft Zira Desktop`, or Linux English female check). Primary presentation should use **Gemini Live (`Kore`)** (with Groq configured as backup).
- **Gemini Live speculative tool calls on rapid back-to-back speech**: If a caller starts speaking the next sentence before Gemini Live's server-side `confirm_message` tool round-trip settles, Google Realtime API may log `server cancelled tool calls` (`speech not done in time after interruption`); speaking naturally after the receptionist finishes `"Is that right?"` / `"Is there anything else I can help you with?"` avoids this race.
- **Physical mobile device / live OBS rehearsal**: Automated WebRTC smoke tests validate bidirectional audio, female voice pitch, receptionist completion loop, and SQLite consolidation with synthesized caller audio; final microphone/speaker acoustics depend on the presentation host audio device.
