# Deployment

## Windows local

Use Python 3.12. Run `setup.bat`, `preflight.bat` and `run.bat`. The app binds to [localhost:8501](http://localhost:8501). Add test tools with `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`.

Copy `.streamlit/secrets.example.toml` to `.streamlit/secrets.toml` for local configuration, or use environment variables supplied by your secret manager. Keep the real keys in that private configuration and out of Git. Environment variables override secrets. Restart the app after changing credentials or models. Run `preflight.bat --online` for authenticated model checks. Check the presentation device, microphone and actual speech playback from the app.

`GEMINI_LIVE_MODEL`, `GEMINI_TEXT_MODEL`, `GROQ_LLM_MODEL` and `GROQ_STT_MODEL` are independent. Hosted Groq speech uses English Orpheus. Set `GROQ_TTS_VOICE` to an English Orpheus voice. The real-time worker uses hosted speech, and the recorded-turn workspace enables it with `GROQ_HOSTED_TTS=1`. `AI_CONNECT_SECONDS`, `AI_RESPONSE_SECONDS`, `GEMINI_TEXT_RESPONSE_SECONDS`, `AI_BREAKER_FAILURES`, `AI_COOLDOWN_SECONDS`, `AI_MAX_COOLDOWN_SECONDS` and `AI_ADDITIONAL_RETRIES` tune request and recovery budgets. Gemini text uses a minimum of 10 seconds for its REST deadline. Provider-supplied retry delays override shorter local cooldowns.

For a private, single-user demo, set `LOCAL_DEMO_PERSIST=1` to retain confirmed messages, call records and subscriber preferences in `data/client_demo.sqlite3`. In-progress calls, circuit state and live audit events are session-local. An earlier V2 database stays separate and requires an explicit migration if needed.

## Streamlit Community Cloud

1. Put the extracted project contents in a private GitHub repository approved for the demo. Keep real secrets, the .env file, local data and the virtual environment out of Git.
2. In [Streamlit Community Cloud](https://share.streamlit.io/), set the entry point to `app.py`, select Python 3.12, and add provider credentials under **Secrets** after restricting viewer access. Keep `LOCAL_DEMO_PERSIST=0`.
3. Test HTTPS browser recording, playback, both providers' availability, and offline recovery using the [presentation rehearsal](PRESENTATION.md).

The updated application was exercised locally. Community Cloud remains a deployment option. [Deployment guide](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
