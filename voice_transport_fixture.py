"""Synthetic loopback worker for Playwright's local WebRTC transport test only."""
import asyncio
import json
import logging
from array import array
from math import pi, sin

from livekit import rtc
from livekit.agents import AgentServer, AutoSubscribe, JobContext, cli

from voice_config import AGENT_NAME, load_settings

LOG = logging.getLogger("voice.fixture")
server = AgentServer(num_idle_processes=1)


@server.rtc_session(agent_name=AGENT_NAME)
async def fixture(ctx: JobContext):
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    participant = await ctx.wait_for_participant()
    subscribed = asyncio.Event()
    disconnect = asyncio.Event()
    track = None

    def subscribe(remote_track, publication, owner):
        nonlocal track
        if owner.identity == participant.identity and publication.kind == rtc.TrackKind.KIND_AUDIO:
            track = remote_track
            subscribed.set()

    ctx.room.on("track_subscribed", subscribe)

    @ctx.room.on("participant_disconnected")
    def left(owner):
        if owner.identity == participant.identity:
            disconnect.set()

    for publication in participant.track_publications.values():
        if publication.track:
            subscribe(publication.track, publication, participant)

    async def send(**data):
        LOG.info("Fixture sending %s", ", ".join(data))
        await ctx.room.local_participant.publish_data(json.dumps(data), topic="voice.status", reliable=True)
        if "provider" in data:
            await ctx.room.local_participant.set_attributes({"voice.status": json.dumps(data)})

    source = rtc.AudioSource(48000, 1)
    playback = rtc.LocalAudioTrack.create_audio_track("transport-test-tone", source)
    try:
        async with asyncio.timeout(16):
            await subscribed.wait()
        LOG.info("Fixture subscribed to browser microphone")
        await ctx.room.local_participant.publish_track(
            playback, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )
        await send(provider="Fixture transport", state="listening")
        frames = rtc.AudioStream(track, sample_rate=48000, num_channels=1)

        async def verify_mic():
            async for event in frames:
                if max(map(abs, event.frame.data), default=0) > 50:
                    LOG.info("Fixture received non-silent browser samples")
                    await send(turn={"index": 1, "role": "assistant", "text": "Received non-silent microphone audio."})
                    return

        async def send_audio():
            frame = rtc.AudioFrame(
                data=array("h", (int(7000 * sin(2 * pi * 500 * i / 48000)) for i in range(960))).tobytes(),
                sample_rate=48000, num_channels=1, samples_per_channel=960,
            )
            while not disconnect.is_set():
                await source.capture_frame(frame)
                await asyncio.sleep(0.02)

        verify_task = asyncio.create_task(verify_mic())
        disconnected_task = asyncio.create_task(disconnect.wait())
        audio_task = None
        try:
            done, _ = await asyncio.wait(
                (verify_task, disconnected_task), timeout=30, return_when=asyncio.FIRST_COMPLETED,
            )
            if verify_task not in done or disconnected_task in done:
                return
            verify_task.result()
            audio_task = asyncio.create_task(send_audio())
            await asyncio.wait((disconnected_task,), timeout=90)
        finally:
            tasks = [task for task in (verify_task, disconnected_task, audio_task) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await frames.aclose()
    finally:
        await source.aclose()
        ctx.shutdown(reason="synthetic transport fixture finished")


if __name__ == "__main__":
    load_settings()
    cli.run_app(server)
