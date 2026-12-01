# Verification report

Verified on 27 November 2026 on Windows with Python 3.12, Streamlit 1.67.0 and installed Chrome.

| QA cycle | Executed checks |
|---|---|
| Architecture and dependencies | Application startup, Python compilation and dependency resolution. Kept Streamlit, the seven pages and the existing session and SQLite repositories. |
| Functional and API | 55 automated tests passed. Verified live-request shapes, error categories, retries, breaker cooldowns, Retry-After, SDK transport errors, recovery, independent extraction circuits and device-speech fallback. |
| Call continuity | Tests preserve consent, the original call ID, accepted transcription and answered fields across provider switches. Partial speech is discarded. Dual outages preserve earlier answers and route typed input offline. SQLite tests verify atomic single-record confirmation. |
| Security | Checked invalid/oversized input, safe error messages, refusal without fan-out, subscriber scoping, session isolation and simulated-event labeling. |
| Browser | Chrome passed desktop and mobile layouts, offline correction and confirmation, inbox, privacy-safe CSV, SMS, bundled WAV playback, synthetic microphone recording and the simulated Gemini-to-Groq handoff. A credentialed browser session played a Gemini native WAV and verified that the supplied credentials did not appear in the page or browser requests. |
| Operational | Presentation tests completed a Gemini-to-Groq transition, confirmed one message and verified inbox and dashboard counts. Both-provider outage and next-call simulated recovery were also exercised in AppTest. |

## Credentialed provider checks

- Gemini Live and Gemini Flash model listing succeeded. Gemini Live accepted a synthetic recording and returned both transcription and native WAV. The recorded-input turn took **6.329 s** with the first audio chunk at **4.05 s**. A subsequent typed turn took **2.798 s** with the first chunk at **1.36 s**.
- Groq listed the configured chat, transcription and speech model IDs. The Whisper-plus-LLM synthetic audio turn took **0.802 s**. Groq returned a valid constrained JSON draft in **0.867 s**.
- Gemini Flash extraction encountered service errors and timeouts. In the routed test, a real Gemini extraction timeout switched the same call to Groq, which produced a validated draft in **12.511 s total**. The separate Gemini Live conversation path was verified.
- Groq Orpheus returned a model-terms requirement. Hosted speech generation remains unverified for this account. The default is browser/device speech. Browser playback progress and a synthetic recorder cannot establish human audibility or physical microphone quality.
- Measurements are observed server turns or first returned chunks. They exclude caller recording and playback actions. No claim is made that every turn reaches the 1–3 second target.

## Reproduce

1. Run `setup.bat`, then install `requirements-dev.txt` to run the tests.
2. Run `.venv\Scripts\python.exe -m pytest -q`. Start the app using `run.bat`, then run `.venv\Scripts\python.exe browser_smoke.py` in another terminal. The script uses Chrome from Program Files or Playwright Chromium if installed.
3. Configure keys privately and run `preflight.bat --online` or **System health → Run Preflight Checks**. Follow the [presentation guide](PRESENTATION.md) to check the microphone, audio and provider path on the presentation device.
4. Verify a hosted HTTPS deployment separately. Community Cloud, a physical microphone and carrier connectivity were outside the executed verification.
