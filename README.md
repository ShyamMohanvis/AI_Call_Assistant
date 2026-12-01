# Personal Call Assistant

## Client showcase

Start with the [presentation guide](PRESENTATION_GUIDE.md). The showcase launcher includes the full-screen Command Centre, QR-powered caller and subscriber portals, and role-scoped live inbox updates. Use the [presentation script](PRESENTATION_SCRIPT.md) and the [release verification report](RELEASE_TEST_REPORT.md) before the client rehearsal.

## Real-time browser calling

Use [the real-time voice setup and rehearsal guide](LIVE_VOICE.md) to launch the Streamlit app with its LiveKit voice worker. The **Live call** page then includes a hands-free phone and a separate offline demonstration. The [optional private SIP lab](sip-lab/README.md) covers Asterisk and Linphone, and [the voice verification report](VOICE_TEST_REPORT.md) records what was exercised.


An independent Streamlit MVP for a proposed MTN Ghana missed-call service. The demo uses fictional subscribers and simulates carrier forwarding, provisioning and SMS.

## Start on Windows

1. Install [Python 3.12](https://www.python.org/downloads/) with the Python Launcher.
2. Extract the ZIP, then run `setup.bat`, `preflight.bat` and `run.bat`.
3. Open [the local app](http://localhost:8501). In **Live call**, leave the provider on **Automatic**. The app selects Gemini Live, Groq or Offline. Select **Offline** to rehearse without cloud access.
4. Simulate an incoming call, agree as the caller and enter the sample responses. Read back and confirm. Open **Subscriber inbox**, **SMS preview** and **Operator dashboard**.

## Configure and verify cloud providers

Copy `.streamlit/secrets.example.toml` to `.streamlit/secrets.toml` and set the keys privately. Environment variables take precedence. Provider keys stay on the server. Restart the app after configuring them. Run **Service availability → Run Preflight Checks** for model access and rehearse a voice turn to verify generation. [Google AI Studio](https://aistudio.google.com/apikey) · [Groq Console](https://console.groq.com/keys)

In Automatic mode, Gemini Live handles native speech and transcription. Groq uses Whisper and a text model with device speech by default. Offline uses typed input and bundled audio. If a provider fails, the app retains completed caller answers, consent and the call ID. If a recording never produced a usable transcript and both providers fail, type that reply to continue.

## Documentation

- [Deployment](DEPLOYMENT.md)
- [Architecture](ARCHITECTURE.md)
- [Provider research](RESEARCH_REPORT.md)
- [Presentation rehearsal](PRESENTATION.md)
- [Security and production requirements](SECURITY.md)
- [Verification report](TEST_REPORT.md)
- [Known limitations](KNOWN_LIMITATIONS.md)
