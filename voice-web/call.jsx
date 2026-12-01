// Room and audio primitives follow the official LiveKit React agent starter.
import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Room, RoomEvent } from 'livekit-client';
import { RoomAudioRenderer, RoomContext } from '@livekit/components-react';
import './phone.css';
import { setLiveCallAudioActive } from './device-speech.js';

const params = new URLSearchParams(location.hash.slice(1));
const labels = {
  incoming: 'Ready for call', connecting: 'Connecting', answering: 'Connecting',
  listening: 'Listening', speaking: 'Speaking', thinking: 'Understanding',
  reconnecting: 'Reconnecting', ended: 'Call ended', unavailable: 'Call unavailable',
};
const formatTime = (seconds) =>
  [Math.floor(seconds / 60), seconds % 60].map((part) => String(part).padStart(2, '0')).join(':');
const emptyLevel = { caller: 0, agent: 0 };

export function CallApp({requestCredentials, reportLevels, subscriberName = 'Personal Call Assistant', mobile = false} = {}) {
  const current = useRef(null);
  const callRef = useRef({});
  const [room, setRoom] = useState(null);
  const [status, setStatus] = useState('incoming');
  const [provider, setProvider] = useState('');
  const [seconds, setSeconds] = useState(0);
  const [muted, setMuted] = useState(false);
  const [speaker, setSpeaker] = useState(true);
  const [needsAudio, setNeedsAudio] = useState(false);
  const [turns, setTurns] = useState([]);
  const [levels, setLevels] = useState(emptyLevel);
  const [delay, setDelay] = useState(null);
  const [notice, setNotice] = useState('');
  const [saved, setSaved] = useState(false);
  const [speechStatus, setSpeechStatus] = useState("");
  const [micInfo, setMicInfo] = useState({label: '', published: false, lastAudioAt: ''});
  const [micTestStatus, setMicTestStatus] = useState('');
  const [micTestUrl, setMicTestUrl] = useState('');

  function finish(nextRoom, state, message = '') {
    if (current.current !== nextRoom) return;
    current.current = null;
    callRef.current = {};
    setLiveCallAudioActive(false);
    nextRoom.localParticipant?.trackPublications?.forEach((pub) => {
      try { pub.track?.stop(); } catch {}
    });
    setRoom(null);
    setLevels(emptyLevel);
    setStatus(state);
    if (message) setNotice(message);
    void nextRoom.disconnect();
  }

  useEffect(() => {
    const cleanup = () => { void current.current?.disconnect(); setLiveCallAudioActive(false); };
    window.addEventListener('pagehide', cleanup);
    return () => { window.removeEventListener('pagehide', cleanup); cleanup(); };
  }, []);

  useEffect(() => {
    if (!room) return;
    const sample = window.setInterval(() => {
      if (current.current !== room) return;
      const call = callRef.current;
      if (call.started) {
        setSeconds(Math.floor((performance.now() - call.started) / 1000));
        if (!call.ready && performance.now() - (call.lastSync || 0) > 1000) {
          call.lastSync = performance.now();
          void room.localParticipant.publishData(new Uint8Array([1]), {reliable: true, topic: 'voice.sync'}).catch(() => {});
        }
      }
      const agent = [...room.remoteParticipants.values()].find((p) => p.isAgent);
      const caller = room.localParticipant.audioLevel;
      const remote = agent?.audioLevel || 0;
      setLevels({ caller, agent: remote });
      if (caller > 0.025 || remote > 0.025) {
        const ts = new Date().toLocaleTimeString();
        const micPub = [...room.localParticipant.trackPublications.values()].find((p) => p.kind === 'audio');
        setMicInfo({label: micPub?.track?.mediaStreamTrack?.label || 'Default microphone', published: Boolean(micPub?.track), lastAudioAt: ts});
      }
      if (call.started && reportLevels) void reportLevels({caller, agent: remote});
      if (caller > 0.04) call.lastVoice = performance.now();
      if (remote > 0.03 && !call.heardAgent && call.lastVoice) {
        const elapsed = performance.now() - call.lastVoice;
        if (elapsed > 160 && elapsed < 15000) setDelay(elapsed / 1000);
        call.lastVoice = undefined;
      }
      call.heardAgent = remote > 0.03;
    }, 80);
    return () => window.clearInterval(sample);
  }, [room, reportLevels]);

  async function start() {
    if (current.current) return;
    setLiveCallAudioActive(true);
    const nextRoom = new Room({adaptiveStream: true});
    current.current = nextRoom;
    callRef.current = {};
    setRoom(nextRoom);
    setStatus('connecting');
    setProvider('');
    setTurns([]);
    setSeconds(0);
    setDelay(null);
    window.speechSynthesis?.cancel();
    setSpeechStatus('');
    setNotice('');
    setSaved(false);
    setMuted(false);
    setSpeaker(true);
    setNeedsAudio(false);
    nextRoom.on(RoomEvent.AudioPlaybackStatusChanged, (canPlay) => setNeedsAudio(!canPlay));
    nextRoom.on(RoomEvent.Reconnecting, () => setStatus('reconnecting'));
    nextRoom.on(RoomEvent.Reconnected, () => {
      setStatus(callRef.current.lastState || 'answering');
      void nextRoom.localParticipant.publishData(new Uint8Array([1]), {reliable: true, topic: 'voice.sync'}).catch(() => {});
    });
    nextRoom.on(RoomEvent.Disconnected, () => finish(nextRoom, 'ended',
      callRef.current.terminal || 'The voice connection closed.'));
    function receive(payload) {
      if (!payload || current.current !== nextRoom) return;
      let data;
      try { data = JSON.parse(payload); } catch { return; }
      const call = callRef.current;
      if (data.provider) {
        call.ready = true;
        window.speechSynthesis?.cancel();
        setProvider(data.provider);
        setNotice('');
      }
      if (data.state && labels[data.state]) {
        call.lastState = data.state;
        if (data.state === 'speaking') window.speechSynthesis?.cancel();
        if (data.state === 'ended' || data.state === 'unavailable') {
          call.terminal = data.message;
          finish(nextRoom, data.state, data.message);
          return;
        }
        setStatus(data.state);
      }
      if (data.turn) setTurns((existing) => existing.some((turn) => turn.index === data.turn.index)
        ? existing : [...existing, data.turn].sort((a, b) => a.index - b.index).slice(-100));
      if (data.saved) setSaved(true);
    }
    nextRoom.on(RoomEvent.DataReceived, (bytes, participant, _kind, topic) => {
      if (participant?.isAgent && topic === 'voice.status') receive(new TextDecoder().decode(bytes));
    });
    nextRoom.on(RoomEvent.ParticipantAttributesChanged, (attributes, participant) => {
      if (participant.isAgent) receive(attributes['voice.terminal'] || attributes['voice.status']);
    });
    nextRoom.on(RoomEvent.ParticipantConnected, (participant) => {
      if (participant.isAgent) receive(participant.attributes['voice.terminal'] || participant.attributes['voice.status']);
    });
    nextRoom.on(RoomEvent.ParticipantDisconnected, (participant) => {
      if (participant.isAgent) {
        finish(nextRoom, 'ended', callRef.current.terminal || 'Call ended.');
      }
    });

    let step = 'token';
    try {
      // Ask for playback during the initiating click, then publish one continuous mic track.
      void nextRoom.startAudio().catch(() => setNeedsAudio(true));
      const {serverUrl, participantToken} = requestCredentials ? await requestCredentials() : await legacyCredentials();
      if (current.current !== nextRoom) return;
      step = 'room';
      await nextRoom.connect(serverUrl, participantToken, {maxRetries: 1, websocketTimeout: 8000});
      if (current.current !== nextRoom) { await nextRoom.disconnect(); return; }
      step = 'microphone';
      // Mark the track ready before asking the worker to greet so the first words can play.
      await nextRoom.localParticipant.setMicrophoneEnabled(true, {
        echoCancellation: true, noiseSuppression: true, autoGainControl: true,
      });
      const micPub = [...nextRoom.localParticipant.trackPublications.values()].find((p) => p.kind === 'audio');
      setMicInfo({label: micPub?.track?.mediaStreamTrack?.label || 'Default microphone', published: Boolean(micPub?.track), lastAudioAt: new Date().toLocaleTimeString()});
      if (current.current !== nextRoom) { await nextRoom.disconnect(); return; }
      callRef.current.started = performance.now();
      if (!callRef.current.lastState) setStatus('answering');
      void nextRoom.localParticipant.publishData(new Uint8Array([1]), {reliable: true, topic: 'voice.sync'}).catch(() => {});
      window.setTimeout(() => {
        if (current.current === nextRoom && !callRef.current.ready) {
          finish(nextRoom, 'unavailable', 'The voice service did not answer. Please try again.');
        }
      }, 32000);
    } catch (error) {
      console.warn('Voice connection failed at', step, error.name);
      const micError = step === 'microphone';
      finish(nextRoom, 'unavailable', micError
        ? 'Microphone access failed. Check your browser permission and input device, then try again.'
        : mobile && step === 'token' && error.status ? error.message
          : 'Could not connect to the voice service. Check the local services or use Offline demonstration.');
    }
  }

  async function toggleMute() {
    const local = current.current;
    if (!local) return;
    try {
      await local.localParticipant.setMicrophoneEnabled(muted, {
        echoCancellation: true, noiseSuppression: true, autoGainControl: true,
      });
      setMuted(!muted);
    } catch { setNotice('Could not change the microphone. Check browser permissions.'); }
  }

  return <main className="phone">
    {room && <RoomContext.Provider value={room}><RoomAudioRenderer muted={!speaker}/></RoomContext.Provider>}
    <header><span className="status" role="status">{labels[status]}</span><strong>{formatTime(seconds)}</strong></header>
    <section className="identity">
      <div className="avatar" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/>
        </svg>
      </div>
      <h1>{subscriberName}</h1>
      <p>{room ? 'Call connected' : 'Personal Call Assistant'}</p>
    </section>
    <div className="wave" aria-label="Voice waveform" role="img">
      {Array.from({length: 27}, (_, i) => {
        const signal = i < 13 ? levels.caller : levels.agent;
        const shape = 0.23 + 0.77 * Math.abs(Math.sin(i * 1.19));
        return <i key={i} style={{height: (5 + Math.min(signal * 2, 1) * shape * 41) + 'px'}}/>;
      })}
    </div>
    <div className="controls">
      {!room ? <button className="start" onClick={() => void start()}>Start call</button> : <>
        <button aria-pressed={muted} onClick={() => void toggleMute()} disabled={status === 'connecting'}>{muted ? 'Unmute mic' : 'Mute mic'}</button>
        <button className="end" onClick={() => finish(room, 'ended')}>End call</button>
      </>}
    </div>
    {room && needsAudio && <button className="secondary" onClick={() => void room.startAudio()}>Enable audio</button>}
    <div className="feedback" aria-live="polite">
      {notice && <p>{notice}</p>}
      {saved && <p>Message delivered.</p>}
    </div>
  </main>;
}

async function legacyCredentials() {
  const response = await fetch('/join', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({ticket:params.get('ticket')}), signal:AbortSignal.timeout(10000),
  });
  if (!response.ok) throw new Error('The call could not be authorised. Reload the Streamlit app.');
  return response.json();
}

const root = document.getElementById('root');
if (root) createRoot(root).render(<CallApp/>);
