"""Playwright checks for the embedded phone and actual local LiveKit connection.

Run against the local voice stack. Fixture mode additionally expects the synthetic worker
in voice_transport_fixture.py and sends a real fake-microphone track via Chromium.
"""
import argparse
import os
from time import perf_counter

from playwright.sync_api import expect, sync_playwright


def open_phone(page, url):
    page.goto(url)
    sidebar = page.get_by_test_id("stExpandSidebarButton")
    page.get_by_text("Executive overview", exact=True).first.wait_for(state="attached")
    expanded_here = sidebar.is_visible()
    if expanded_here:
        sidebar.click()
    page.get_by_text("Live call", exact=True).first.click()
    if expanded_here:
        page.get_by_test_id("stSidebarCollapseButton").click()
    frame = page.frame_locator("iframe").first
    expect(frame.get_by_role("status")).to_have_text("Incoming call")
    expect(frame.get_by_role("button", name="Start call")).to_be_visible()
    expect(page.get_by_text("Caller agrees", exact=True)).to_have_count(0)
    return frame


def run(url, fixture):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", args=[
            "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required",
        ])
        context = browser.new_context(viewport={"width": 390, "height": 844}, permissions=["microphone"])
        page = context.new_page()
        page.on("console", lambda event: print(event.text) if event.text.lower().startswith("voice ") else None)
        connections = []
        if fixture:
            def proxy(route):
                connections.append(route)
                route.connect_to_server()
            page.route_web_socket("ws://127.0.0.1:7880/**", proxy)
        frame = open_phone(page, url)
        started = perf_counter()
        frame.get_by_role("button", name="Start call").click()
        if fixture:
            expect(frame.get_by_role("status")).to_have_text("Listening", timeout=25000)
            expect(frame.get_by_text("Fixture transport")).to_be_visible()
            frame.get_by_text("Live transcript", exact=True).click()
            expect(frame.get_by_text("Received non-silent microphone audio.", exact=False)).to_be_visible(timeout=25000)
            peak = frame.locator(".wave i").evaluate_all(
                "bars => Math.max(...bars.slice(13).map(b => parseFloat(b.style.height)))")
            if peak <= 5:
                frame.locator(".wave i").nth(16).evaluate(
                    "bar => new Promise((resolve, reject) => { const t = setInterval(() => {"
                    "if (parseFloat(bar.style.height) > 5) { clearInterval(t); resolve(); }"
                    "}, 50); setTimeout(() => { clearInterval(t); reject('No remote audio signal'); }, 5000); })")
            print(f"Microphone signal received and remote audio level observed after {perf_counter() - started:.2f} s")
            expect(frame.locator("audio").first).to_have_js_property("paused", False)
            page.get_by_test_id("stExpandSidebarButton").click()
            page.get_by_test_id("stSidebar").get_by_text("Presentation mode", exact=True).click()
            page.get_by_test_id("stSidebarCollapseButton").click()
            expect(frame.get_by_role("status")).to_have_text("Listening")
            expect(frame.get_by_text("Fixture transport")).to_be_visible()
            assert len(connections) == 1
            connections[0].close(code=1012, reason="Test signal interruption")
            deadline = perf_counter() + 15
            while len(connections) < 2 and perf_counter() < deadline:
                page.wait_for_timeout(150)
            assert len(connections) >= 2, "The LiveKit signal socket did not reconnect"
            expect(frame.get_by_role("status")).to_have_text("Listening", timeout=15000)
            expect(frame.get_by_text("Received non-silent microphone audio.", exact=False)).to_be_visible()
            print("Streamlit rerun and one LiveKit signal reconnection preserved the call and transcript")
            frame.get_by_role("button", name="Mute mic").click()
            expect(frame.get_by_role("button", name="Unmute mic")).to_have_attribute("aria-pressed", "true")
            frame.get_by_role("button", name="Unmute mic").click()
            frame.get_by_role("button", name="Speaker on").click()
            expect(frame.get_by_role("button", name="Speaker off")).to_have_attribute("aria-pressed", "false")
            frame.get_by_role("button", name="End call").click()
            expect(frame.get_by_role("status")).to_have_text("Call ended")
            frame.get_by_role("button", name="Start call").click()
            expect(frame.get_by_role("status")).to_have_text("Listening", timeout=25000)
            frame.get_by_role("button", name="End call").click()
        else:
            expect(frame.get_by_role("status")).to_have_text("Voice service unavailable", timeout=32000)
            assert "temporarily unavailable" in frame.locator("main").inner_text(), frame.locator("main").inner_text()
            print(f"Worker answered from the embedded LiveKit room in {perf_counter() - started:.2f} s")
            page.get_by_text("Offline demonstration", exact=True).click()
            expect(page.get_by_role("button", name="Simulate incoming call")).to_be_visible()
        context.close()

        denied = browser.new_context()
        denied_page = denied.new_page()
        cdp = denied.new_cdp_session(denied_page)
        cdp.send("Browser.setPermission", {"permission": {"name": "microphone"},
                 "setting": "denied", "origin": url, "embeddedOrigin": "http://127.0.0.1:8765"})
        denied_frame = open_phone(denied_page, url)
        denied_frame.get_by_role("button", name="Start call").click()
        expect(denied_frame.get_by_text("Microphone access failed", exact=False)).to_be_visible(timeout=15000)
        denied.close()
        browser.close()
    print("Embedded phone, microphone permission handling and disconnect checks passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=os.getenv("DEMO_TEST_URL", "http://127.0.0.1:8508"))
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args()
    run(args.url, args.fixture)
