# Personal Call Assistant showcase

Independent client demonstration using fictional subscribers. The Windows launcher opens a loopback Streamlit Command Centre, the role-scoped mobile gateway, and the existing LiveKit worker.

## Start the showcase

1. Install Python 3.12 and Node.js 22 or later. Copy `.env.example` to `.env` and set the Gemini and Groq API keys privately. Review the Groq Orpheus model terms in your own account before using it. Use an authorised LiveKit project or a local development server.
2. From this project directory run `run-showcase.bat`. For a loopback rehearsal with a downloaded LiveKit executable, run `run-showcase.bat --local-livekit "C:\path\to\livekit-server.exe"`.
3. Run `preflight-showcase.bat --online --speech` for the Gemini Live audio handshake, Groq account catalogue, and a short Groq-hosted WAV. Missing access exits nonzero. The checks do not establish microphone conversation quality or speaker audibility.
4. Open [the local Streamlit app](http://127.0.0.1:8501). Select the fictional subscriber and use **Presentation Command Centre**. The **Full screen** control uses the browser’s fullscreen API. Open **Presenter controls** to select the scenario or inject a failure, **Join by QR** to access the two device links, and **Voicemail comparison** to demonstrate the structured readback.

For local browser practice, use **Open caller link** and **Open subscriber link** from separate browsers or profiles. Loopback links reach only the computer that runs the showcase. If live audio is unavailable, the browser can read the status aloud. Use **Live call → Offline demonstration** to continue the scripted demonstration. The original offline launcher remains `run.bat`.

## Call mode and diagnostics

The fictional showcase uses an opening disclosure, then listens for the caller's message. Its stored permission status is **not requested**. Callers can decline at any time. Set `VOICE_REQUIRE_CONSENT=1` in the local environment and restart to rehearse explicit permission. Private telephone calls always use that permission-required mode. Review local requirements before deploying with real callers.

The Command Centre shows business-facing service labels. Set `SHOWCASE_TECHNICAL_DIAGNOSTICS=1` on a restricted developer workstation and restart to reveal a separate technical drawer. Leave the setting off for client presentations.

## Private HTTPS for mobile phones

- Use a dedicated hostname reachable over your authorised test LAN or VPN. Set `SHOWCASE_PUBLIC_ORIGIN=https://your-private-hostname` and set the browser-facing LiveKit endpoint to reachable `wss://`. Use LiveKit credentials valid for that endpoint.
- Terminate TLS with a certificate trusted by the participating phones. The included [Caddy template](Caddyfile.showcase.example) exposes only the mobile paths on port 8770 and preserves HTTPS forwarding to the loopback gateway. Its `tls internal` example requires trust of your private CA on test devices. Use your existing trusted certificate setup where available.
- Keep Streamlit, the original voice token endpoint on 8765, and the FastAPI listener on loopback. Restrict access to the HTTPS frontend on the approved network. The gateway checks both the origin and HTTPS scheme. Mobile sessions cannot access the operator paths.
- Select a rehearsal scenario and generate both links. Ask the caller and subscriber to scan the appropriate codes. Each code expires after five minutes and can be exchanged once. Portal sessions expire after 25 minutes. Generate a fresh caller code for another call or after a permission-denied attempt.

## Client rehearsal

1. Open the Subscriber Inbox on device B before device A starts the call. Keep the Command Centre visible on device C. Confirm that the inbox belongs to the intended fictional subscriber.
2. On A, grant microphone access, wait for the automated disclosure, and say “This is Sena Mensah. Kindly ask Akua to confirm tomorrow’s delivery by two in the afternoon.” Check that the operator sees provisional fields and source turns.
3. Interrupt with “Actually, make that three this afternoon.” Check that the correction is reflected in the draft. Wait for the complete updated read-back and say “Yes, that is right.” The assistant plays a closing line and ends the call.
4. Check one new notification on B, one confirmed message on both B and C, a clearly simulated SMS preview, and the spoken brief control. Test read and unread status, reconnect the subscriber portal, and verify deletion on an expendable rehearsal message.
5. For **Automatic service recovery**, wait for **Listening** after the opening disclosure and at least one completed turn. Press **Presentation Failure Test**. The operator view marks the transition as injected and, when the backup plays audio, reports seconds from the switch to worker playout. Confirm once after the corrected read-back.
6. Rehearse **Backup voice service** in a fresh call. Use the caller’s browser response estimate and independently timed speaker playback to evaluate the hosted path. Try the speaker and headphones, normal and loud speech, a quiet pause, a microphone permission denial, and a temporary network interruption.

| Scenario | Ghanaian English rehearsal cue |
| --- | --- |
| Urgent business delivery | “Please tell Akua our driver will reach Tema by half past two. It’s urgent.” |
| Appointment confirmation | “Kindly confirm the appointment next Tuesday at Adabraka, around ten in the morning.” |
| Personal callback | “This is Kojo. Please ask her to call me after four this afternoon.” |
| Caller changes a detail | “Actually, please make that three, instead of two.” |
| Caller declines message-taking | “No thank you, please. I won’t leave a message.” |
| Automatic service recovery | Leave name and purpose, then inject while the assistant is listening. |
| Both voice services unavailable | Rehearse in the offline controls or on an isolated stack with both keys absent. |
| Private SIP call forwarding | Call 6002 from the private Android handset and leave it unanswered. |
| Subscriber notification delivery | Confirm one voicemail while both mobile and operator portals are open. |

Write down timings and unexpected spellings, particularly names, local place names and “half past” times. Rehearsal cues are examples for human callers. The display reports device or worker events from the actual current session.

## Private telephone lab

Follow the [Asterisk, LiveKit SIP and Linphone guide](sip-lab/README.md). For a showcase operator on the same authorised lab host, use `python start_voice.py --showcase --rehearsal`. Verify normal 6002 answer, 6002 no-answer diversion, direct 6001, consent, callback readback and one inbox record. The backup must produce server-side Orpheus audio that the Android handset can hear. The subscriber’s device-generated spoken brief is a separate feature.

See the [release verification report](RELEASE_TEST_REPORT.md) for executed evidence and gaps.

The [presentation script](PRESENTATION_SCRIPT.md) includes the client-facing sequence and the venue rehearsal checks.
