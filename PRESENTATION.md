# Presentation guide

For the hands-free presentation and provider-switch rehearsal, use the [real-time voice guide](LIVE_VOICE.md).

## Original demonstration

Run **System health → Run Preflight Checks** before a cloud demonstration. Check the model listing, record a microphone sample, and listen to the bundled and device voices. In **Live call → Automatic**, start a fictional call, consent to the possible use of Gemini or Groq, and record a short caller reply. Check the transcript and play the generated response. Use headphones. Finish the read-back and confirm before showing the subscriber and operator views.

## Rehearse automatic switching without contacting providers

1. Turn on **Presentation mode**, then **Presentation failover simulation**. Leave **AI provider** on **Automatic** and **Inject on next provider request** on **No injected failure**.
2. Start a call. The simulated provider begins as **Gemini Live**. Click **Caller agrees**, type `My name is Ama.` and send. Wait for the message question.
3. Select **Gemini timeout**, **Gemini quota exhaustion**, or **Gemini service failure**. Send `Please confirm our delivery.` The simulated route changes to **Groq**. The original call and name remain in the transcript, and the next question asks about urgency.
4. Answer the remaining questions. Read back the draft and click **Caller confirms · save message**. Show the single record in the subscriber inbox, then the SMS preview and the dashboard’s switch count. Under **System health**, point out the transition's **Simulation** source.
5. To show full outage, choose **Both providers unavailable** during a fresh simulated Gemini call. The current typed reply is processed offline, and completed answers remain. **Simulate provider recovery** clears test conditions for the next automatic call. An active Groq or offline call stays with that provider.

Simulation responses and faults stay local and are labeled in the app. Turn-based playback pauses during failover and resumes from the latest completed step. Carrier routing, provisioning and SMS remain simulated. The 500-subscriber and 20-concurrent-call numbers are pilot targets.

## Offline rehearsal

Select **Offline** and use the same seven scenarios in **Live call**. Try a business delivery, a refused call and a corrected callback time. **Reset demo** clears messages, calls, settings and simulation history from the current demo repository.
