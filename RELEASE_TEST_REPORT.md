# Personal Call Assistant V3 · release verification

**28 November 2026 · Windows · Chrome · local LiveKit**

## Release checks

- 118 automated tests passed (`python -m pytest -q`, 34.47s), covering the original 113 permissions, call-continuity, greeting, refusal, correction, service vocabulary, subscriber delivery and closing playback tests, plus 5 new tests in `test_voice_tts_recovery.py` for Groq rate-limit reset parsing, circuit breaking, server-side speech recovery, paraphrased readback arming, and caller refusal phrases.
- Chrome verified the business-facing Command Centre and mobile caller page. The normal presentation hid technical diagnostics. Both QR images decoded to the exact scoped URLs. Switching the subscriber and refreshing the operator session now loads the matching subscriber view.
- Live integration used the configured hosted services. Tests supplied prerecorded fictional English through Chrome's microphone track and recorded the browser, worker and SQLite results. The opening, closing and screened-response clips are vetted, pre-generated speech. Dynamic recognition and conversation used real hosted requests.
- The streamlined call stored permission as **not requested**, kept the disclosure state separate, and required a completed read-back before accepting confirmation. The permission-required workflow was verified by the regression suite. Private telephone calls still require explicit permission.

## Observed hosted calls

| Scenario | Observed result |
| --- | --- |
| Delivery | Hosted speech and recognition carried the call through confirmation, one inbox row, subscriber notification, and automatic termination after the closing line. Latest observed caller-audio-end to browser Speaking was 2.285 s / 1.281 s (worker response 7.984 s, confirmation to end 5.72 s). |
| Appointment | The appointment details read back correctly and the subscriber and Command Centre received the confirmed message. Latest observed caller-audio-end to browser Speaking was 1.944 s / 2.41 s (worker response 1.703 s, confirmation to end 7.23 s). |
| Callback | Hosted Groq STT, GPT-OSS, and ResilientGroqTTS carried the callback-only call through confirmation and automatic termination. Observed browser Speaking was 3.542 s / 2.625 s (worker response 2.515 s, confirmation to end 6.41 s). |
| Correction | Hosted Groq caller changed the delivery time from two to three. The assistant read back the new time, armed confirmation, saved one record, and ended after closing. Observed browser Speaking was 2.44 s / 2.859 s (worker response 2.609 s, confirmation to end 6.68 s). |
| Automatic service recovery | An injected primary interruption switched the live call from Gemini Live to Groq. It retained the same call ID, opening and permission state, and completed conversation turns. Backup audio began after **1.14 s** at the worker (browser Speaking 2.055 s, worker response 1.391 s, confirmation to end 6.85 s). Confirmation produced one saved record and one subscriber notification, and Chrome reached Call ended after the closing audio. |
| Caller refusal & mic denial | Spoken refusal (`"No thank you, I will not leave a message."`) ended the call cleanly without saving a message. Denying microphone permission displayed the clear microphone access failure message. |

Seven complete hosted calls were confirmed across delivery, appointment, correction and automatic recovery, including repeat runs with separate call IDs. The synthetic-input callback rehearsal verified the recognized half-past-four request and exposed a duplicate read-back phrase. The concise callback read-back and preservation of compound messages passed their regression tests. Cold browser connections and rate limits interrupted the complete callback-only rehearsal. These are individual observations. Browser Speaking, worker playout, and physical speaker measurements are distinct. Carrier forwarding and SMS remain simulated. Physical microphones, acoustics, live PSTN and scanning on a separate handset are outside this local Chrome verification.

## Reproduce

1. Start the showcase with the local LiveKit option in the [presentation guide](PRESENTATION_GUIDE.md).
2. Run `preflight-showcase.bat --online --speech`, then `python -m pytest -q`.
3. Run `python browser_hosted_v3.py` in the configured Windows environment. The script opens separate operator, caller and subscriber contexts and measures actual hosted calls. Use a fresh fictional subscriber or choose one with `--subscriber`. To select individual cases, append `--case` for each.
4. Use the [presentation script](PRESENTATION_SCRIPT.md) for the spoken client rehearsal.
