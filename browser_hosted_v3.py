"""Run five real hosted calls through the Windows Chrome showcase."""
from argparse import ArgumentParser
import base64
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter
import subprocess

from playwright.sync_api import expect, sync_playwright

from browser_showcase_smoke import decode_qr
from journey import SUBSCRIBERS
from showcase_store import ShowcaseStore
from voice_config import db_path
from voice_state import CLOSING, TECHNICAL

CASES = {
    "delivery": ("Gemini Live", "My name is Alex Wells and please confirm tomorrow's delivery at two in the afternoon.", None),
    "appointment": ("Gemini Live", "My name is Emma Wells and please confirm my appointment next Tuesday at ten in the morning.", None),
    "callback": ("Groq", "My name is Daniel Wells and please call me back after half past four.", None),
    "correction": ("Groq", "My name is Nina Wells and please confirm tomorrow's delivery at two in the afternoon.", "Actually, please change the delivery time to three in the afternoon."),
    "failover": ("Gemini Live", "My name is Mira Wells and please confirm tomorrow's delivery at two in the afternoon.", None),
}
MICROPHONE = """
Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {value: async function () {
  if (!window.rehearsalAudio) {
    const context = new AudioContext({sampleRate: 48000});
    window.rehearsalAudio = {context, mic: context.createMediaStreamDestination()};
  }
  return new MediaStream([window.rehearsalAudio.mic.stream.getAudioTracks()[0].clone()]);
}});
window.speakFromFile = async function (encoded) {
  const {context, mic} = window.rehearsalAudio;
  await context.resume();
  const audio = await context.decodeAudioData(Uint8Array.from(atob(encoded), x => x.charCodeAt(0)).buffer);
  const source = context.createBufferSource();
  source.buffer = audio;
  source.connect(mic);
  await new Promise(resolve => { source.onended = resolve; source.start(); });
};
"""


def compile_phrases(path):
    phrases = {"confirm": "Yes, that is right.", "readback": "Please read the message back to me.",
               "identity": "You are the Personal Call Assistant."}
    for key, (_, speech, correction) in CASES.items():
        phrases[key] = speech
        if correction:
            phrases[key + "_correction"] = correction
    commands = [
        "Add-Type -AssemblyName System.Speech",
        "$format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, "
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)",
    ]
    for key, speech in phrases.items():
        file = str(path / f"{key}.wav").replace("'", "''")
        escaped = speech.replace("'", "''")
        commands.extend([
            "$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()",
            "$fem = $voice.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Gender -eq [System.Speech.Synthesis.VoiceGender]::Female -and $_.VoiceInfo.Culture.Name.StartsWith('en', [System.StringComparison]::OrdinalIgnoreCase) } | Select-Object -First 1",
            "if ($fem) { $voice.SelectVoice($fem.VoiceInfo.Name) }",
            "$voice.Rate = 1",
            f"$voice.SetOutputToWaveFile('{file}', $format)",
            f"$voice.Speak('{escaped}')",
            "$voice.Dispose()",
        ])
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "\n".join(commands)], check=True)
    return {file.stem: base64.b64encode(file.read_bytes()).decode() for file in path.glob("*.wav")}


def wait_until(page, check, description, timeout=24):
    deadline = perf_counter() + timeout
    while perf_counter() < deadline:
        if result := check():
            return result
        page.wait_for_timeout(120)
    raise AssertionError(description)


def run_case(browser, url, store, case, clips, subscriber_id, primary_only=False):
    service, _, correction = CASES[case]
    if primary_only:
        service = "Gemini Live"
    contexts = []
    observed = []
    try:
        operator = browser.new_context(viewport={"width": 1440, "height": 1000})
        caller = browser.new_context(viewport={"width": 390, "height": 844}, permissions=["microphone"])
        subscriber = browser.new_context(viewport={"width": 390, "height": 844})
        contexts += [operator, caller, subscriber]
        caller.add_init_script(MICROPHONE)
        stage_page = operator.new_page()
        stage_page.goto(url)
        picker = stage_page.get_by_role("combobox", name="Fictional subscriber")
        expect(picker).to_be_visible()
        if subscriber_id != "pilot-001":
            picker.click()
            stage_page.get_by_role("option", name=SUBSCRIBERS[subscriber_id], exact=True).click()
        stage = stage_page.frame_locator("iframe").first
        expect(stage.get_by_text(SUBSCRIBERS[subscriber_id], exact=True).first).to_be_visible()
        expect(stage.get_by_role("heading", name="Personal Call Assistant")).to_be_visible()
        for label in ("Primary voice service", "Backup voice service"):
            expect(stage.get_by_text(re.compile(rf"^{label} (available|unavailable|unchecked)$"))).to_be_visible()
        expect(stage.get_by_text("Automatic recovery enabled", exact=True)).to_be_visible()
        assert not stage.get_by_text("Technical diagnostics", exact=True).count()
        stage.get_by_role("button", name="Full screen").click()
        assert stage.locator("body").evaluate("() => !!document.fullscreenElement")
        stage.locator("body").evaluate("() => document.exitFullscreen()")
        stage.get_by_role("button", name="Presenter controls", exact=True).click()
        stage.get_by_label("Rehearsal scenario").select_option(case)
        stage.get_by_label("Start voice service").select_option(service)
        stage.get_by_role("button", name="Generate QR links").click()
        links = {}
        for role in ("caller", "subscriber"):
            item = stage.get_by_role("link", name=f"Open {role} link")
            expect(item).to_be_visible()
            links[role] = item.get_attribute("href")
            image = stage.get_by_role("img", name=f"Join as demonstration {role} QR code").get_attribute("src")
            assert decode_qr(image, links[role])
        inbox = subscriber.new_page()
        inbox.goto(links["subscriber"])
        expect(inbox.get_by_text("Updates connected")).to_be_visible()
        inbox.locator(".inbox-message, .empty").first.wait_for(state="visible")
        stale_notice = inbox.get_by_role("button", name="Dismiss")
        if stale_notice.is_visible():
            stale_notice.click()
        phone = caller.new_page()
        phone.goto(links["caller"])
        expect(phone.get_by_role("heading", name="Personal Call Assistant")).to_be_visible()
        old = store.live(subscriber_id) or {}
        phone.get_by_role("button", name="Start call").click()
        status = phone.locator(".phone .status")
        expect(status).to_have_text("Speaking", timeout=43000)
        call = wait_until(phone, lambda: new_projection(store, old.get("id"), case, subscriber_id), "No live call projection")
        call_id = call["id"]

        def current():
            data = store.live(subscriber_id) or {}
            return data if data.get("id") == call_id else {}

        def listening():
            expect(status).to_have_text("Listening", timeout=25000)

        def send(key):
            phone.evaluate("(encoded) => window.speakFromFile(encoded)", clips[key])
            return perf_counter()

        def response(key):
            previous = sum(turn["role"] == "assistant" for turn in current().get("turns", []))
            started = send(key)
            deadline = started + 24
            while perf_counter() < deadline:
                state = status.inner_text(timeout=3500)
                if state == "Speaking":
                    observed.append(round(perf_counter() - started, 3))
                    break
                if state == "Voice service unavailable":
                    raise AssertionError("The voice service could not complete the turn")
                if sum(turn["role"] == "assistant" for turn in current().get("turns", [])) > previous:
                    break
                phone.wait_for_timeout(110)
            else:
                raise AssertionError("No hosted response reached the caller")
            listening()

        listening()
        wait_until(phone, lambda: current().get("collecting"), "Streamlined opening did not start message-taking")
        assert current()["consentStatus"] == "not_requested"
        response(case)
        try:
            wait_until(phone, lambda: current().get("awaitingConfirmation"), "Readback not ready yet", timeout=3)
        except AssertionError:
            response("readback")
        wait_until(phone, lambda: current().get("awaitingConfirmation"), "No completed readback for " + case)
        if correction:
            response(case + "_correction")
            wait_until(phone, lambda: current().get("awaitingConfirmation") and
                       re.search(r"\b(?:3|three)\b", current().get("fields", {}).get("summary", {}).get("value", ""), re.I),
                       "Corrected deadline did not reach the new readback")
        recovery = None
        if case == "failover":
            before = current()
            if stage.get_by_role("button", name="Close presenter drawer").is_visible():
                stage.get_by_role("button", name="Close presenter drawer").click()
            stage.get_by_role("button", name="Presenter controls", exact=True).click()
            trigger = stage.get_by_role("button", name="Presentation Failure Test")
            expect(trigger).to_be_enabled(timeout=10000)
            trigger.click()
            expect(stage.get_by_role("region", name="Service availability").get_by_text("Automatic service recovery", exact=True)).to_be_visible()
            wait_until(phone, lambda: current().get("recovery"), "Backup service did not play audio")
            listening()
            after = current()
            assert after["provider"] == "Groq" and after["turns"][:len(before["turns"])] == before["turns"]
            assert after["consentStatus"] == before["consentStatus"] == "not_requested"
            assert not any("unavailable right now" in t["text"].casefold() for t in after["turns"])
            assert after["awaitingConfirmation"]
            recovery = after["recovery"]

        started = send("confirm")
        try:
            wait_until(phone, lambda: current().get("saved"), "First confirmation was not recorded", timeout=9)
        except AssertionError:
            listening()
            response("readback")
            wait_until(phone, lambda: current().get("awaitingConfirmation"), "Readback did not re-arm")
            started = send("confirm")
            wait_until(phone, lambda: current().get("saved"), "Confirmation was not recorded")
        expect(inbox.get_by_text("New confirmed message", exact=True)).to_be_visible(timeout=23000)
        expect(stage.get_by_text("Confirmed message in inbox", exact=True)).to_be_visible()
        expect(status).to_have_text("Call ended", timeout=20000)
        final = wait_until(phone, lambda: current() if current().get("saved") and not current().get("active") else None, "No final saved projection")
        records = [record for record in store.repo.messages(subscriber_id) if record.id == call_id]
        logs = [log for log in store.repo.calls() if log.id == call_id]
        assert len(records) == len(logs) == 1
        assert records[0].consent_status == "not_requested" and records[0].disclosure_completed
        assert final["provider"] == ("Groq" if case == "failover" else service)
        assert any(CLOSING.casefold() in turn["text"].casefold() for turn in final["turns"]), "Closing line missing"
        assert all(not TECHNICAL.search(turn["text"]) for turn in final["turns"] if turn["role"] == "assistant")
        if case == "callback":
            assert records[0].callback_requested and records[0].callback_preference
        elif case in {"delivery", "correction", "failover"}:
            assert records[0].callback_requested is None
        print(f"{case}: confirmed one record and ended after closing; response status {observed}; "
              f"worker response {final.get('latency')}; backup playout {recovery}; "
              f"confirmation to end {perf_counter()-started:.2f}s", flush=True)
    except Exception:
        live = store.live(subscriber_id) or {}
        print(case, "failed:", {key: live.get(key) for key in
              ("scenario", "state", "collecting", "awaitingConfirmation", "saved", "outcome", "recovery")}, flush=True)
        print("Fictional trace:", repr([(x["role"],x["text"][:210]) for x in live.get("turns", [])]).encode("ascii","replace").decode(), flush=True)
        raise
    finally:
        for context in reversed(contexts):
            context.close()


def new_projection(store, previous, case, subscriber_id):
    live = store.live(subscriber_id) or {}
    return live if live.get("id") != previous and live.get("scenario") == case and live.get("active") else None


def main():
    parser = ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8501")
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--subscriber", choices=SUBSCRIBERS, default="pilot-002")
    parser.add_argument("--primary-only", action="store_true", help="Run non-recovery cases with the primary voice service")
    args = parser.parse_args()
    expect.set_options(timeout=16000)
    with TemporaryDirectory(prefix="mtn-v3-hosted-") as directory, sync_playwright() as playwright:
        clips = compile_phrases(Path(directory))
        browser = playwright.chromium.launch(channel="chrome", args=["--autoplay-policy=no-user-gesture-required"])
        store = ShowcaseStore(db_path())
        failed = []
        for case in args.case or CASES:
            try:
                run_case(browser, args.url, store, case, clips, args.subscriber, args.primary_only)
            except Exception as exc:
                failed.append(case)
                print(str(exc).encode("ascii", "replace").decode()[:2800], flush=True)
        browser.close()
        if failed:
            raise SystemExit("Failed cases: " + ", ".join(failed))


if __name__ == "__main__":
    main()
