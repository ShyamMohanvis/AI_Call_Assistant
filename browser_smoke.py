"""Run against a running local Streamlit instance using Chrome or Playwright Chromium."""
import os
from time import perf_counter
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE_URL = os.getenv("DEMO_TEST_URL", "http://127.0.0.1:8501")
expect.set_options(timeout=15000)
CHROME = Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"


def choose(page, label, value):
    page.get_by_role("combobox", name=label).click()
    page.get_by_role("option", name=value, exact=True).click()



def check_simulated_failover(page):
    page.goto(BASE_URL)
    page.get_by_text("Presentation mode", exact=True).click()
    page.get_by_text("Presentation failover simulation", exact=True).click()
    expect(page.get_by_text("All provider responses and failures here are simulated.", exact=False)).to_be_visible()
    page.get_by_role("button", name="Simulate incoming call").click()
    expect(page.get_by_text("Gemini Live · No answer", exact=True)).to_be_visible()
    page.get_by_role("button", name="Caller agrees").click()

    def turn(value, next_prompt):
        page.get_by_role("textbox", name="Caller response").fill(value)
        page.get_by_role("button", name="Send response").click()
        expect(page.get_by_text(next_prompt, exact=True)).to_be_visible()

    turn("My name is Ama.", "What would you like me to tell the subscriber?")
    page.get_by_text("Gemini quota exhaustion", exact=True).click()
    expect(page.get_by_role("radio", name="Gemini quota exhaustion")).to_be_checked()
    turn("Please confirm our delivery before 4 PM.", "Is the message urgent?")
    expect(page.get_by_text("Simulated switch · Gemini Live → Groq", exact=False)).to_be_visible()
    page.get_by_role("button", name="Simulate provider recovery").click()
    expect(page.get_by_text("Simulated recovery check passed.", exact=False)).to_be_visible()
    expect(page.get_by_text("Groq · No answer", exact=True)).to_be_visible()
    turn("No", "Would you like them to call back?")
    turn("No", "Review and correct the draft")
    expect(page.get_by_role("textbox", name="Caller name")).to_have_value("Ama")
    page.get_by_role("button", name="Read back message").click()
    page.get_by_role("button", name="Caller confirms · save message").click()
    expect(page.get_by_text("Confirmed message saved", exact=False)).to_be_visible()
    page.get_by_text("Subscriber inbox", exact=True).first.click()
    expect(page.get_by_text("1 message · 1 unread", exact=True)).to_be_visible()
    page.get_by_text("Operator dashboard", exact=True).first.click()
    expect(page.get_by_text("1 provider switches across completed calls", exact=True)).to_be_visible()
    page.get_by_text("Service availability", exact=True).first.click()
    expect(page.get_by_role("heading", name="Fallback events")).to_be_visible()


def run():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=str(CHROME) if CHROME.exists() else None,
            args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--mute-audio"],
        )
        context = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 900},
                                      permissions=["microphone"], reduced_motion="reduce")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE_URL)
        expect(page.get_by_role("heading", name="Personal AI Call Assistant", exact=True).first).to_be_visible()
        page.get_by_role("button", name="Open live call").click()
        choose(page, "Voice service", "Offline")
        choose(page, "Demo scenario", "Caller corrects a captured message")
        page.get_by_role("button", name="Simulate incoming call").click()
        expect(page.locator("audio")).to_have_count(1)
        audio = page.locator("audio")
        started = perf_counter()
        audio.evaluate("(el) => el.play()")
        page.wait_for_function("document.querySelector('audio').currentTime > 0")
        playback_s = perf_counter() - started
        audio.evaluate("(el) => el.pause()")
        page.get_by_role("button", name="Caller agrees").click()
        from engine import SCENARIOS
        sample = SCENARIOS["Delivery confirmation"]
        for value, prompt in (
            (sample["name"], "What would you like me to tell the subscriber?"),
            (sample["reason"], "Is the message urgent?"),
            ("Yes", "Would you like them to call back?"),
            ("Yes", "What time would suit you? You can say anytime."),
            (sample["callback"], "Review and correct the draft"),
        ):
            page.get_by_role("button", name=f"Use scenario response · {value}", exact=True).click()
            expect(page.get_by_text(prompt, exact=True)).to_be_visible()
        page.get_by_role("button", name="Use caller correction: before 4 PM").click()
        expect(page.get_by_role("textbox", name="Callback preference")).to_have_value("Before 4 PM")
        page.get_by_role("button", name="Read back message").click()
        expect(page.get_by_role("heading", name="Confirm the message")).to_be_visible()
        page.get_by_role("button", name="Caller confirms · save message").click()
        expect(page.get_by_text("Confirmed message saved", exact=False)).to_be_visible()
        page.get_by_text("Subscriber inbox", exact=True).first.click()
        expect(page.get_by_text("Callback · Before 4 PM")).to_be_visible()
        page.get_by_text("View transcript", exact=True).click()
        expect(page.get_by_text("Caller · I confirm those details.")).to_be_visible()
        page.get_by_text("SMS preview", exact=True).first.click()
        expect(page.get_by_text("Sign in to your inbox", exact=False)).to_be_visible()
        page.get_by_text("Operator dashboard", exact=True).first.click()
        with page.expect_download() as export:
            page.get_by_role("button", name="Export call activity CSV").click()
        csv = Path(export.value.path()).read_text()
        assert "Confirmed" in csv and "Daniel" not in csv and "Before 4 PM" not in csv
        page.get_by_text("Service availability", exact=True).first.click()
        expect(page.get_by_role("heading", name="Microphone and playback")).to_be_visible()
        page.get_by_role("button", name="Record", exact=True).click()
        page.wait_for_timeout(1800)
        page.get_by_role("button", name="Stop recording").click()
        expect(page.get_by_text("Browser microphone audio received", exact=False)).to_be_visible()
        mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True,
                                  has_touch=True, device_scale_factor=2)
        mobile.goto(BASE_URL)
        mobile.get_by_role("button", name="Open live call").click()
        expect(mobile.get_by_role("button", name="Simulate incoming call")).to_be_visible()
        assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth")
        mobile.get_by_role("button", name="Simulate incoming call").click()
        expect(mobile.get_by_role("button", name="Caller agrees")).to_be_visible()
        if os.getenv("DEMO_TEST_SCREENSHOT"):
            mobile.screenshot(path=os.environ["DEMO_TEST_SCREENSHOT"])
        rehearsal = context.new_page()
        rehearsal.on("pageerror", lambda error: errors.append(str(error)))
        check_simulated_failover(rehearsal)
        assert not errors, errors
        browser.close()
        print(f"Local bundled WAV play-to-progress observation: {playback_s:.3f} s")
        print("PASS desktop call, audio playback, correction, confirmation, inbox, SMS, CSV, microphone, mobile layout and simulated Gemini-to-Groq continuity")


if __name__ == "__main__":
    run()
