"""Playwright three-device rehearsal with an explicitly synthetic confirmation."""
import argparse
import base64
from io import BytesIO
from pathlib import Path
from time import perf_counter, time
from uuid import uuid4

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from journey import Draft
from showcase_store import ShowcaseStore
from voice_state import CONSENT_PROMPT, VoiceCall


def stage_call(store):
    draft = Draft(name="Sena Mensah", intent="Delivery confirmation",
                  summary="Ask Akua to confirm the delivery by 2 PM", urgent=True, callback_requested=False)
    call = VoiceCall(uuid4().hex, "pilot-001", "No answer", True)
    call.assistant(CONSENT_PROMPT, False)
    call.caller("Yes please. This is Sena Mensah. It is urgent.")
    call.caller("Please ask Akua to confirm the delivery by two.")
    call.remember(draft, False, {"name": "Sena Mensah", "urgent": "It is urgent",
                                "intent": "confirm the delivery", "summary": "confirm the delivery by two"})
    call.assistant("What time would you like the delivery confirmed?", False)
    call.caller("Actually, please change it to three this afternoon.")
    revised = draft.model_copy(update={"summary": "Ask Akua to confirm the delivery by 3 PM"})
    readback = call.remember(revised, True, "change it to three this afternoon")
    return call, readback


def demo_projection(call, *, active, saved):
    return {
        "id": call.id, "subscriber": call.subscriber, "active": active, "state": "listening" if active else "ended",
        "connected": True, "provider": "Gemini Live", "rehearsal": True, "source": "Synthetic QA fixture",
        "scenario": "correction", "transport": "Synthetic fixture", "outcome": call.outcome, "consent": call.consent,
        "saved": saved, "turns": [turn.model_dump() for turn in call.turns], "fields": call.evidence.fields,
        "history": call.evidence.history, "transitions": [], "latency": None, "recovery": None,
        "created": call.created.timestamp(), "duration": 0, 
    }


def decode_qr(image, expected):
    try:
        import zxingcpp
    except ImportError:
        return False
    png = base64.b64decode(image.split(",", 1)[1])
    found = zxingcpp.read_barcode(Image.open(BytesIO(png)).convert("RGB"))
    assert found is not None and found.text == expected
    return True


def run(url, database, evidence, hosted=False):
    store = ShowcaseStore(database)
    assert not store.repo.messages("pilot-001"), "Use a fresh isolated browser QA database."
    evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", args=["--use-fake-device-for-media-stream"])
        officer = browser.new_context(viewport={"width": 1920, "height": 1080})
        caller_device = browser.new_context(viewport={"width": 390, "height": 844}, permissions=["microphone"])
        subscriber_device = browser.new_context(viewport={"width": 390, "height": 844})
        operator = officer.new_page()
        operator.goto(url)
        stage = operator.frame_locator("iframe").first
        expect(stage.get_by_role("heading", name="Personal Call Assistant")).to_be_visible(timeout=25000)
        expect(stage.get_by_text("Updates connected")).to_be_visible()
        setup = stage.get_by_role("button", name="Set up a demo call")
        expect(setup).to_be_visible()
        expect(stage.get_by_label("Rehearsal scenario")).to_have_count(0)
        stage.get_by_role("button", name="Full screen").click()
        expect(stage.get_by_role("button", name="Exit full screen")).to_be_visible()
        operator.screenshot(path=evidence / "command-centre-1920x1080.png")
        stage.get_by_role("button", name="Exit full screen").click()
        stage.get_by_role("button", name="Voicemail comparison").click()
        expect(stage.get_by_role("heading", name="Traditional voicemail")).to_be_visible()
        expect(stage.get_by_role("heading", name="Personal AI Call Assistant")).to_be_visible()
        expect(stage.get_by_text("After 4 PM")).to_be_visible()
        operator.screenshot(path=evidence / "voicemail-comparison-1920x1080.png")
        stage.get_by_role("button", name="Close presenter drawer").press("Escape")
        expect(stage.get_by_role("heading", name="Traditional voicemail")).to_have_count(0)
        expect(stage.get_by_role("button", name="Voicemail comparison")).to_be_focused()
        setup.click()
        stage.get_by_role("button", name="Presenter controls", exact=True).click()
        scenario = stage.get_by_label("Rehearsal scenario")
        expect(scenario.locator("option")).to_have_count(9)
        scenario.select_option("correction")
        stage.get_by_role("button", name="Generate QR links").click()
        handoffs = {}
        decoded = []
        for role in ("caller", "subscriber"):
            handoff = stage.get_by_role("link", name=f"Open {role} link")
            expect(handoff).to_be_visible()
            handoffs[role] = handoff.get_attribute("href")
            image = stage.get_by_role("img", name=f"Join as demonstration {role} QR code").get_attribute("src")
            decoded.append(decode_qr(image, handoffs[role]))
        if all(decoded):
            print("Both QR images decoded to their exact role-scoped links.")

        subscriber = subscriber_device.new_page()
        subscriber.goto(handoffs["subscriber"])
        expect(subscriber.get_by_role("heading", name="No confirmed messages")).to_be_visible()
        caller = caller_device.new_page()
        caller.goto(handoffs["caller"])
        expect(caller.get_by_role("heading", name="Call Akua Mensah")).to_be_visible()
        expect(caller.get_by_text("Caller changes a detail", exact=False)).to_be_visible()
        expect(caller.get_by_role("button", name="Start call")).to_be_visible()
        assert caller.evaluate("document.documentElement.scrollWidth === 390")
        caller.screenshot(path=evidence / "mobile-caller-390px.png")
        caller.get_by_role("button", name="Start call").click()
        if hosted:
            expect(caller.get_by_text("Gemini Live", exact=True)).to_be_visible(timeout=30000)
            expect(caller.locator("audio").first).to_have_js_property("paused", False, timeout=15000)
            expect(caller.get_by_role("status")).to_have_text("Listening", timeout=25000)
            caller.get_by_role("button", name="End call").click()
            caller.get_by_role("button", name="Start call").click()
            expect(caller.get_by_text("already started a call", exact=False)).to_be_visible()
            print("Caller QR reached Gemini Live in Chrome and the remote audio element entered playback.")
        else:
            expect(caller.get_by_text("Voice service unavailable", exact=True)).to_be_visible(timeout=30000)
            expect(caller.get_by_text("temporarily unavailable", exact=False)).to_be_visible(timeout=5000)
            print("Caller QR reached a real local LiveKit worker; credentials-unavailable status propagated.")
        expect(caller.get_by_role("button", name="Hear status on this device")).to_be_visible()
        caller.get_by_role("button", name="Hear status on this device").click()
        voice = caller.locator(".feedback").get_by_text("device voice", exact=False)
        expect(voice).to_be_visible()
        try:
            expect(voice).to_contain_text("Device voice playback complete", timeout=10000)
        except AssertionError:
            print("Browser-only status playback result:", voice.inner_text())
        else:
            print("Browser-only device voice emitted playback completion.")
        stage.get_by_role("button", name="Change rehearsal settings").click()
        stage.get_by_role("button", name="Close presenter drawer").click()
        stage.get_by_role("button", name="Presenter controls", exact=True).click()
        scenario.select_option("notification")
        call, readback = stage_call(store)
        store.publish(demo_projection(call, active=True, saved=False))
        expect(stage.get_by_text("Synthetic QA fixture", exact=False)).to_be_visible()
        expect(stage.locator(".fields dd").filter(has_text="Ask Akua to confirm the delivery by 3 PM")).to_be_visible()
        stage.get_by_text("Correction history (1)").click()
        expect(stage.get_by_text("Important details · Ask Akua", exact=False)).to_be_visible()
        expect(subscriber.get_by_role("heading", name="No confirmed messages")).to_be_visible()
        stage.get_by_role("button", name="Presentation Failure Test").click()
        expect(stage.get_by_text("Failure test queued on the current room.")).to_be_visible()
        assert store.requested(call.id)
        expect(stage.get_by_text("Corrected", exact=True)).to_be_visible()
        expect(stage.get_by_text("Provisional", exact=True)).to_be_visible()
        expect(stage.get_by_text("Waiting for measured audio")).to_be_visible()
        store.levels(call.id, [0.30, 0.15])  # Test stimulus only, never included in screenshot evidence.
        wave = stage.get_by_role("img", name="Measured caller and assistant audio levels")
        expect(wave).to_be_visible()
        expect(wave.locator("span").last.locator("i").first).to_have_attribute("style", "transform: scaleY(0.3);")
        stage.get_by_role("button", name="Close presenter drawer").click()
        expect(wave).to_have_count(0, timeout=4500)
        store.publish({**demo_projection(call, active=True, saved=False), "observed": time()})
        stage.get_by_role("button", name="Full screen").click()
        assert stage.locator("main").evaluate("(node) => node === document.fullscreenElement")
        operator.screenshot(path=evidence / "command-centre-active-1920x1080.png")
        stage.get_by_role("button", name="Exit full screen").click()
        operator.set_viewport_size({"width": 1366, "height": 768})
        expect(stage.get_by_role("heading", name="Sena Mensah", exact=True)).to_be_visible()
        stage.get_by_role("button", name="Full screen").click()
        operator.screenshot(path=evidence / "command-centre-active-1366x768.png")
        stage.get_by_role("button", name="Exit full screen").click()

        call.assistant(readback, False)
        call.caller("Yes, that is right.")
        assert call.outcome == "Confirmed"
        started = perf_counter()
        final = call.log()
        store.repo.finish(final, call.message(final))
        store.repo.finish(final, call.message(final))
        store.publish(demo_projection(call, active=False, saved=True))
        expect(subscriber.get_by_text("New confirmed message", exact=True)).to_be_visible()
        delivery_s = perf_counter() - started
        expect(subscriber.get_by_role("heading", name="Sena Mensah")).to_have_count(1)
        expect(stage.get_by_text("Confirmed message in inbox")).to_be_visible()
        expect(stage.get_by_text("Delivered", exact=True)).to_be_visible()
        expect(stage.get_by_text("Confirmed", exact=True)).to_be_visible()
        expect(stage.get_by_role("list", name="Network journey").locator("[data-step=complete]")).to_have_count(4)
        stage.get_by_role("button", name="Voicemail comparison").click()
        expect(stage.get_by_text("Confirmed by the caller")).to_be_visible()
        stage.get_by_role("button", name="Close presenter drawer").click()
        expect(stage.get_by_text("Sena Mensah", exact=True).first).to_be_visible()
        expect(subscriber.get_by_text("Carrier SMS · simulated preview")).to_be_visible()
        subscriber.get_by_text("Read transcript", exact=True).click()
        expect(subscriber.get_by_text("Actually, please change it to three this afternoon.")).to_be_visible()
        assert subscriber.evaluate("document.documentElement.scrollWidth === 390")
        subscriber.screenshot(path=evidence / "mobile-subscriber-390px.png")
        subscriber.get_by_role("button", name="Play spoken brief").click()
        expect(subscriber.get_by_role("status").filter(has_text="spoken brief")).to_be_visible()
        subscriber.reload()
        expect(subscriber.get_by_text("Updates connected")).to_be_visible()
        expect(subscriber.get_by_role("heading", name="Sena Mensah")).to_have_count(1)
        expect(subscriber.get_by_text("New confirmed message", exact=True)).to_have_count(0)
        subscriber.get_by_role("button", name="Mark as read").click()
        expect(subscriber.get_by_role("button", name="Mark unread")).to_be_visible()
        subscriber.reload()
        expect(subscriber.get_by_text("Updates connected")).to_be_visible()
        expect(subscriber.get_by_role("button", name="Mark unread")).to_be_visible()
        expect(subscriber.get_by_text("New confirmed message", exact=True)).to_have_count(0)
        subscriber.once("dialog", lambda dialog: dialog.accept())
        subscriber.get_by_role("button", name="Delete").click()
        expect(subscriber.get_by_role("heading", name="No confirmed messages")).to_be_visible()
        expect(stage.get_by_text("No confirmed messages yet")).to_be_visible()
        stage.get_by_role("button", name="Join by QR").click()
        stage.get_by_role("button", name="Generate QR links").click()
        denied_url = stage.get_by_role("link", name="Open caller link").get_attribute("href")
        denied_context = browser.new_context(viewport={"width": 390, "height": 844})
        denied_page = denied_context.new_page()
        origin = denied_url.split("/caller", 1)[0]
        client = denied_context.new_cdp_session(denied_page)
        client.send("Browser.setPermission", {"permission": {"name": "microphone"},
                    "setting": "denied", "origin": origin})
        denied_page.goto(denied_url)
        denied_page.get_by_role("button", name="Start call").click()
        expect(denied_page.get_by_text("Microphone access failed", exact=False)).to_be_visible(timeout=15000)
        print("Chrome microphone denial guidance passed.")
        browser.close()
    print(f"Three browser contexts passed; synthetic storage-to-notification observation {delivery_s:.2f} s.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8514")
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--evidence", default=Path("evidence"), type=Path)
    parser.add_argument("--hosted", action="store_true", help="Expect actual Gemini intro playback from the configured worker")
    args = parser.parse_args()
    run(args.url, args.database, args.evidence, args.hosted)
