"""Voice input and playback for the shared call workspace."""
import base64
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from journey import ASSETS, say
from providers import GEMINI, OFFLINE, VOICES, friendly_error
from providers.offline_provider import accept_turn, move_stage

ASSET_DIR = Path(__file__).parent / "assets"


def browser_speak(text):
    encoded = base64.b64encode(text.encode()).decode()
    components.html(f"""
    <button id="say" style="background:#ffcb05;color:#191919;border:0;border-radius:8px;
    padding:9px 14px;cursor:pointer;font:600 14px sans-serif">Play with device voice</button>
    <button id="stop" style="background:white;color:#191919;border:1px solid #bbb;
    border-radius:8px;padding:8px;cursor:pointer">Stop</button>
    <span id="status" role="status" style="font:13px sans-serif"></span>
    <script>
    const status = document.getElementById('status');
    document.getElementById('say').onclick = () => {{
      if (!('speechSynthesis' in window)) {{ status.textContent = 'Device voice unavailable'; return; }}
      const text = new TextDecoder().decode(Uint8Array.from(atob('{encoded}'), c => c.charCodeAt(0)));
      const femRe = /\\b(zira|aria|jenny|michelle|sonia|libby|samantha|victoria|karen|moira|tessa|serena|fiona|kate|natasha|neerja|heera|hazel|susan|catherine|female)\\b/i;
      const maleRe = /\\b(david|mark|george|daniel|ravi|alex|fred|arthur|james|thomas|oliver|paul|ryan|guy|andrew|troy|austin|male)\\b/i;
      const female = (speechSynthesis.getVoices() || []).find((v) =>
        (v.lang || '').toLowerCase().startsWith('en') && femRe.test(v.name || '') && !maleRe.test(v.name || '')
      );
      if (!female) {{ status.textContent = 'Verified English female device voice unavailable'; return; }}
      const speech = new SpeechSynthesisUtterance(text);
      const requested = performance.now();
      speech.voice = female;
      speech.lang = female.lang || 'en-US';
      speech.onstart = () => status.textContent =
        'Speaking · device start ' + ((performance.now() - requested) / 1000).toFixed(2) + ' s';
      speech.onend = () => status.textContent = 'Playback complete';
      speech.onerror = () => status.textContent = 'Playback stopped or unavailable';
      speechSynthesis.cancel();
      speechSynthesis.speak(speech);
    }};
    document.getElementById('stop').onclick = () => {{
      if ('speechSynthesis' in window) speechSynthesis.cancel();
      status.textContent = 'Playback stopped';
    }};
    window.addEventListener('pagehide', () => {{
      if ('speechSynthesis' in window) speechSynthesis.cancel();
    }});
    </script>""", height=50)


def playback(call):
    if call["audio"]:
        st.caption("Voice response")
        st.audio(call["audio"], format="audio/wav")
    elif call["provider"] == "Offline":
        asset = ASSETS.get(call["stage"])
        if asset and (call["stage"] != "consent" or not call["custom_greeting"]):
            st.caption("Bundled demo audio")
            st.audio(str(ASSET_DIR / asset), format="audio/wav")
    elif not call.get("playback_blocked") and call["turns"][-1].role == "assistant":
        browser_speak(call["turns"][-1].text)


def review_cloud_draft(call, manager):
    try:
        with st.spinner("Extracting caller details…"):
            draft = manager.extract(call)
        # Explicit stage answers take priority over an inferred draft.
        fields = {key: call["fields"][key] for key in ("name", "urgent", "callback_requested", "callback_preference")
                  if key in call["fields"]}
        call["draft"] = draft.model_copy(update=fields)
        call["issue"] = ""
    except Exception as exc:
        call["issue"] = friendly_error(exc)
        if call["stage"] != "review":
            return
    call.update(stage="review", audio=None, revision=call["revision"] + 1)


def voice_controls(call, manager, fallback, finish):
    token = f'{call["id"]}_{call["revision"]}'
    voice = st.selectbox("Assistant voice", VOICES, key="gemini_voice") if call["provider"] == GEMINI and not manager.simulated else None
    source = "Type response" if manager.simulated else st.radio(
        "Caller input", ["Microphone", "Type response"], horizontal=True, key="input_source",
    )
    recording, payload = None, None
    limited = call["attempts"] >= 10
    if source == "Microphone":
        recording = st.audio_input("Record caller response", sample_rate=16000, key="mic_" + token)
        submitted = st.button("Send response", type="primary", disabled=limited, key="send_" + token)
    else:
        with st.form("typed_turn_" + token):
            typed = st.text_area("Caller response", max_chars=2000, key="typed_" + token)
            submitted = st.form_submit_button("Send response", type="primary", disabled=limited)
        payload = typed.strip() or None

    if submitted:
        if not (recording or payload):
            st.warning("Record or type a response, then try again.")
        elif payload and caller_wants_to_stop(payload):
            finish("Declined")
            st.rerun()
        else:
            try:
                call["attempts"] += 1
                call["playback_blocked"] = False
                call["audio"] = None
                with st.spinner("Processing caller response…"):
                    result = manager.respond(call, payload, recording.getvalue() if recording else None, voice)
                if manager.simulated:
                    st.session_state.reset_simulation_picker = True
                if result.caller and caller_wants_to_stop(result.caller):
                    finish("Declined")
                    st.rerun()
                if result.caller:
                    accept_turn(call, result)
                elif call["provider"] == OFFLINE:
                    move_stage(call)
                call.update(revision=call["revision"] + 1, issue=result.notice)
            except Exception as exc:
                call["issue"] = friendly_error(exc)
                call["playback_blocked"] = True
            st.rerun()

    if call["attempts"] >= 10:
        st.caption("Turn limit reached. Review the draft, switch offline or end the call.")
    if call["latencies"]:
        latency = call["latencies"][-1]
        parts = [f"Server turn {latency.total_s:.2f} s"]
        for label, value in (("Speech recognition", latency.stt_s), ("LLM", latency.llm_s),
                             ("Hosted speech", latency.tts_s), ("First audio chunk", latency.first_chunk_s)):
            if value is not None:
                parts.append(f"{label} {value:.2f} s")
        st.caption(" · ".join(parts) + " · Browser playback timing is separate.")

    a, b = st.columns(2)
    if a.button("Review AI draft", disabled=not call["fields"].get("summary")):
        review_cloud_draft(call, manager)
        st.rerun()
    if b.button("Review manually", disabled=not call["fields"].get("summary")):
        from journey import Draft
        call.update(stage="review", audio=None, draft=Draft(**call["fields"]))
        st.rerun()
    if st.button("Continue with offline mode"):
        fallback()
        st.rerun()


def caller_wants_to_stop(text):
    normal = " ".join(text.casefold().strip(" .!?").replace("’", "'").split())
    return normal in {
        "stop", "stop the call", "i withdraw consent", "i don't consent", "no consent",
        "i do not consent", "i don't want to leave a message", "i do not want to leave a message",
        "hang up", "end the call", "please stop",
    }
