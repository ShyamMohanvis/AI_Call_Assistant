import React, { useEffect, useRef, useState } from 'react';
import { Room, RoomEvent } from 'livekit-client';
import { RoomAudioRenderer, RoomContext } from '@livekit/components-react';
import { setLiveCallAudioActive } from './device-speech.js';
import { SettingsDrawer } from './settings-drawer.jsx';

const formatDuration = (seconds) =>
  seconds == null
    ? '00:00'
    : [Math.floor(seconds / 60), Math.floor(seconds % 60)]
        .map((v) => String(v).padStart(2, '0'))
        .join(':');

const stateLabel = {
  connecting: 'Connecting',
  answering: 'Connecting',
  listening: 'Listening',
  thinking: 'Understanding',
  speaking: 'Speaking',
  reconnecting: 'Reconnecting',
  unavailable: 'Unavailable',
  ended: 'Call ended',
};

const AUDIO_PREFS_KEY = 'mtn-demo-audio-prefs';
const BASELINE_KEY = 'mtn-demo-baseline';

function loadAudioPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(AUDIO_PREFS_KEY) || '{}');
    return {
      micDeviceId: raw.micDeviceId || '',
      speakerDeviceId: raw.speakerDeviceId || '',
      noiseSuppression: raw.noiseSuppression ?? true,
      echoCancellation: raw.echoCancellation ?? true,
    };
  } catch {
    return { micDeviceId: '', speakerDeviceId: '', noiseSuppression: true, echoCancellation: true };
  }
}

function getOrInitBaseline() {
  try {
    const existing = Number(sessionStorage.getItem(BASELINE_KEY));
    if (Number.isFinite(existing) && existing > 0) return existing;
    const now = Date.now() / 1000;
    sessionStorage.setItem(BASELINE_KEY, String(now));
    return now;
  } catch {
    return Date.now() / 1000;
  }
}

/* Consistent Lucide icons */
const IconPhone = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/>
  </svg>
);

const IconPhoneOff = () => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7 2 2 0 0 1 1.72 2v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.42 19.42 0 0 1-3.33-2.67m-2.67-3.34a19.79 19.79 0 0 1-3.07-8.63A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91"/>
    <line x1="22" y1="2" x2="2" y2="22"/>
  </svg>
);

const IconQrCode = () => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect width="5" height="5" x="3" y="3" rx="1"/>
    <rect width="5" height="5" x="16" y="3" rx="1"/>
    <rect width="5" height="5" x="3" y="16" rx="1"/>
    <path d="M21 16h-3a2 2 0 0 0-2 2v3"/>
    <path d="M21 21v.01"/>
    <path d="M12 7v3a2 2 0 0 1-2 2H7"/>
    <path d="M3 12h.01"/>
    <path d="M12 3h.01"/>
    <path d="M12 16v.01"/>
    <path d="M16 12h1"/>
    <path d="M21 12v.01"/>
    <path d="M12 21v-1"/>
  </svg>
);

const IconMic = () => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>
    <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
    <line x1="12" x2="12" y1="19" y2="22"/>
  </svg>
);

const IconMicOff = () => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <line x1="2" x2="22" y1="2" y2="22"/>
    <path d="M18.89 13.23A7.12 7.12 0 0 0 19 12v-2"/>
    <path d="M5 10v2a7 7 0 0 0 12 5"/>
    <path d="M15 9.34V5a3 3 0 0 0-5.68-1.33"/>
    <path d="M9 9v3a3 3 0 0 0 5.12 2.12"/>
    <line x1="12" x2="12" y1="19" y2="22"/>
  </svg>
);

const IconCheckCircle = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/>
    <polyline points="22 4 12 14.01 9 11.01"/>
  </svg>
);

const IconInbox = () => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/>
    <path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>
  </svg>
);

const IconSettings = () => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/>
    <circle cx="12" cy="12" r="3"/>
  </svg>
);

const IconClose = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M18 6 6 18"/><path d="m6 6 12 12"/>
  </svg>
);

function Waveform({ samples, active, localLevels }) {
  const bars = 32;
  const usingLocal = active && localLevels != null;
  const hasRemote = active && samples?.length > 0;
  return (
    <div className={`waveform ${active ? 'is-active' : ''}`} role="img" aria-label="Voice waveform">
      {Array.from({ length: bars }, (_, idx) => {
        let level = 0;
        if (usingLocal) {
          const sig = idx < bars / 2 ? localLevels.caller : localLevels.agent;
          const shape = 0.25 + 0.75 * Math.abs(Math.sin(idx * 1.15));
          level = Math.min(1, sig * 2.2) * shape;
        } else if (hasRemote) {
          const sample = samples[idx - (bars - samples.length)] ?? [0, 0];
          level = Math.min(1, Math.max(sample[0], sample[1]) * 1.8);
        }
        const heightPx = active ? Math.max(4, Math.round(4 + level * 32)) : 4;
        return <span key={idx} className="wave-bar" style={{ height: `${heightPx}px` }} />;
      })}
    </div>
  );
}

function MessageCard({ message }) {
  if (!message) {
    return (
      <section className="card delivered-card is-empty">
        <div className="card-head">
          <h2>Delivered Message</h2>
        </div>
        <p className="empty-copy">
          Confirmed messages appear here once the caller approves the readback.
        </p>
      </section>
    );
  }
  const hasUrgency = message.urgent === true;
  const hasCallback = message.callback_requested === true;
  return (
    <section className="card delivered-card is-delivered">
      <div className="card-head">
        <h2>Delivered Message</h2>
        <span className="badge badge-success">
          <IconCheckCircle />
          <span>Delivered</span>
        </span>
      </div>
      <div className="delivered-body">
        <div className="delivered-caller">{message.name || 'Caller'}</div>
        <p className="delivered-summary">{message.summary}</p>
        {(hasUrgency || hasCallback) && (
          <div className="delivered-tags">
            {hasUrgency && <span className="tag tag-urgent">Urgent</span>}
            {hasCallback && (
              <span className="tag tag-callback">
                Callback{message.callback_preference ? `: ${message.callback_preference}` : ' requested'}
              </span>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function InboxCard({ subscriber, messages, schedulingRequests = [], session, api, expired }) {
  const [filter, setFilter] = useState('messages');
  const [actBusy, setActBusy] = useState('');
  const [actNote, setActNote] = useState('');
  const meetingCount = schedulingRequests.length;

  async function actMeeting(req, action) {
    if (!session?.token || !api) return;
    setActBusy(req.request_id);
    setActNote('');
    try {
      const res = await api(`/api/subscriber/scheduling/requests/${req.request_id}/${action}`, session.token, {
        method: 'POST',
        body: action === 'approve' ? { expected_version: req.version } : {},
      });
      const json = await res.json();
      setActNote(action === 'approve' ? `Meeting ${json.status}` : 'Request declined.');
    } catch (err) {
      if (err.status === 401 && expired) expired();
      else setActNote(err.message);
    } finally {
      setActBusy('');
    }
  }
  return (
    <section className="card inbox-card">
      <div className="card-head">
        <div className="head-with-icon">
          <IconInbox />
          <h2>{subscriber} Inbox</h2>
        </div>
        <div className="inline-controls">
          <button
            type="button"
            className={`tab-btn ${filter === 'messages' ? 'is-active' : ''}`}
            style={{ padding: '3px 8px', fontSize: '0.78rem' }}
            onClick={() => setFilter('messages')}
          >
            Messages ({messages.length})
          </button>
          <button
            type="button"
            className={`tab-btn ${filter === 'meetings' ? 'is-active' : ''}`}
            style={{ padding: '3px 8px', fontSize: '0.78rem' }}
            onClick={() => setFilter('meetings')}
          >
            Meetings ({meetingCount})
          </button>
        </div>
      </div>
      {filter === 'meetings' ? (
        meetingCount ? (
          <>
            {actNote && <p className="meta-line" style={{ marginBottom: 6 }}>{actNote}</p>}
            <ul className="inbox-list">
              {schedulingRequests.map((req) => (
                <li key={req.request_id} className="inbox-item">
                  <div className="inbox-item-top">
                    <span className="inbox-sender">{req.payload?.summary || 'Appointment'}</span>
                    <span className={`tag ${req.status === 'BOOKED' ? 'tag-callback' : 'tag-urgent'}`}>{req.status}</span>
                  </div>
                  <p className="inbox-summary">
                    {req.start_utc ? `${req.start_utc.slice(0, 16).replace('T', ' ')} UTC · ${req.timezone}` : 'Time pending clarification'}
                  </p>
                  {(req.payload?.meet_link || req.payload?.html_link || req.payload?.invitation_status === 'SUBMITTED') && (
                    <div className="inbox-tags">
                      {req.payload?.invitation_status === 'SUBMITTED' && <span className="tag tag-callback">Invite sent</span>}
                      {req.payload?.meet_link && (
                        <a className="tag tag-callback" href={req.payload.meet_link} target="_blank" rel="noopener noreferrer">Join Google Meet</a>
                      )}
                      {req.payload?.html_link && (
                        <a className="tag" href={req.payload.html_link} target="_blank" rel="noopener noreferrer">View Event</a>
                      )}
                    </div>
                  )}
                  {req.status.startsWith('PENDING') && (
                    <div className="action-row" style={{ marginTop: 6 }}>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={actBusy === req.request_id}
                        onClick={() => void actMeeting(req, 'approve')}
                      >
                        Approve &amp; Book
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={actBusy === req.request_id}
                        onClick={() => void actMeeting(req, 'decline')}
                      >
                        Decline
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="empty-copy">No meeting requests in this session yet.</p>
        )
      ) : messages.length ? (
        <ul className="inbox-list">
          {messages.map((msg) => (
            <li key={msg.id} className={`inbox-item ${msg.read ? '' : 'is-unread'}`}>
              <div className="inbox-item-top">
                <span className="inbox-sender">
                  {!msg.read && <span className="unread-dot" aria-label="Unread" />}
                  {msg.name || 'Caller'}
                </span>
                <time dateTime={msg.created_at}>
                  {new Date(msg.created_at).toLocaleTimeString('en-GH', {
                    hour: '2-digit',
                    minute: '2-digit',
                    timeZone: 'Africa/Accra',
                  })}
                </time>
              </div>
              <p className="inbox-summary">{msg.summary}</p>
              {(msg.urgent === true || msg.callback_requested === true || (msg.bookings && msg.bookings.length > 0)) && (
                <div className="inbox-tags">
                  {msg.urgent === true && <span className="tag tag-urgent">Urgent</span>}
                  {msg.callback_requested === true && (
                    <span className="tag tag-callback">
                      Callback{msg.callback_preference ? `: ${msg.callback_preference}` : ''}
                    </span>
                  )}
                  {(msg.bookings || []).map((b) => (
                    <span key={b.request_id} className="tag tag-callback">
                      Meeting: {b.status}
                    </span>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty-copy">No messages yet in this demo session.</p>
      )}
    </section>
  );
}

export function Operator({ session, data, expired, api }) {
  const [qrData, setQrData] = useState(null);
  const [qrOpen, setQrOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [audioPrefs, setAudioPrefs] = useState(loadAudioPrefs);
  const [demoBaseline, setDemoBaseline] = useState(getOrInitBaseline);
  const [subscriberOverride, setSubscriberOverride] = useState('');
  const [isFullscreen, setIsFullscreen] = useState(false);

  // Embedded browser demo call state
  const roomRef = useRef(null);
  const callStartedRef = useRef(null);
  const callerTokenRef = useRef(null);
  const lastLevelSentRef = useRef(0);
  const [room, setRoom] = useState(null);
  const [localStatus, setLocalStatus] = useState(null);
  const [localSeconds, setLocalSeconds] = useState(0);
  const [localLevels, setLocalLevels] = useState(null);
  const [localTurns, setLocalTurns] = useState([]);
  const [muted, setMuted] = useState(false);

  const chatEndRef = useRef(null);
  const shellRef = useRef(null);

  useEffect(() => {
    const onFs = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', onFs);
    return () => document.removeEventListener('fullscreenchange', onFs);
  }, []);

  const subscriberName = data?.subscriber || subscriberOverride || session.name;
  const assistantEnabled = data?.preferences?.enabled ?? true;
  const rawLive = data?.live;
  const rawMessages = data?.messages ?? [];

  // Only show live call state belonging to this demo session (or currently active)
  const isSessionLive = Boolean(rawLive && (rawLive.active || (rawLive.observed ?? 0) >= demoBaseline));
  const sessionLive = isSessionLive ? rawLive : null;

  // Filter inbox to messages created during this demo session
  const sessionMessages = rawMessages.filter((m) => {
    const ts = new Date(m.created_at).getTime() / 1000;
    return Number.isFinite(ts) && ts >= demoBaseline - 1;
  });
  const sessionDeliveredMessage = sessionMessages[0] || null;

  const isLocalActive = Boolean(room);
  const isRemoteActive = Boolean(sessionLive?.active);
  const isCallActive = isLocalActive || isRemoteActive;

  let callPhase = 'Ready for call';
  if (isLocalActive) {
    callPhase = stateLabel[localStatus] || 'Connecting';
  } else if (isRemoteActive) {
    callPhase = stateLabel[sessionLive.state] || 'Connecting';
  } else if (
    localStatus === 'ended' ||
    (sessionLive && (sessionLive.state === 'ended' || sessionLive.outcome === 'Confirmed'))
  ) {
    callPhase = 'Call ended';
  } else if (localStatus === 'unavailable' || sessionLive?.outcome === 'Failed') {
    callPhase = 'Unavailable';
  }

  const displaySeconds = isLocalActive
    ? localSeconds
    : isRemoteActive || callPhase === 'Call ended'
      ? (sessionLive?.duration_s ?? sessionDeliveredMessage?.duration_s ?? localSeconds)
      : 0;

  const displayTurns = (sessionLive?.turns?.length ? sessionLive.turns : (callPhase === 'Ready for call' ? [] : localTurns)) ?? [];

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [displayTurns.length]);

  useEffect(() => {
    return () => {
      void roomRef.current?.disconnect();
      setLiveCallAudioActive(false);
    };
  }, []);

  useEffect(() => {
    if (!room) return;
    const timer = window.setInterval(() => {
      if (roomRef.current !== room) return;
      if (callStartedRef.current) {
        setLocalSeconds(Math.floor((performance.now() - callStartedRef.current) / 1000));
      }
      const agent = [...room.remoteParticipants.values()].find((p) => p.isAgent);
      const callerLvl = room.localParticipant?.audioLevel || 0;
      const agentLvl = agent?.audioLevel || 0;
      setLocalLevels({ caller: callerLvl, agent: agentLvl });

      if (callStartedRef.current && callerTokenRef.current && performance.now() - lastLevelSentRef.current > 240) {
        lastLevelSentRef.current = performance.now();
        void api('/api/caller/levels', callerTokenRef.current, {
          method: 'POST',
          body: {
            caller: Math.max(0, Math.min(1, callerLvl)),
            agent: Math.max(0, Math.min(1, agentLvl)),
          },
        }).catch(() => {});
      }
    }, 80);
    return () => window.clearInterval(timer);
  }, [room, api]);

  function handleSaveAudioPrefs(nextPrefs) {
    setAudioPrefs(nextPrefs);
    try {
      localStorage.setItem(AUDIO_PREFS_KEY, JSON.stringify(nextPrefs));
    } catch {}
    if (roomRef.current && nextPrefs.speakerDeviceId) {
      void roomRef.current.switchActiveDevice('audiooutput', nextPrefs.speakerDeviceId).catch(() => {});
    }
  }

  function startFreshDemo() {
    if (roomRef.current) finishLocalCall(roomRef.current, null);
    const now = Date.now() / 1000;
    try {
      sessionStorage.setItem(BASELINE_KEY, String(now));
    } catch {}
    setDemoBaseline(now);
    setLocalStatus(null);
    setLocalTurns([]);
    setLocalSeconds(0);
    setErrorMsg('');
  }

  function resetCurrentConversation() {
    if (roomRef.current) finishLocalCall(roomRef.current, null);
    const now = Date.now() / 1000;
    try {
      sessionStorage.setItem(BASELINE_KEY, String(now));
    } catch {}
    setDemoBaseline(now);
    setLocalStatus(null);
    setLocalTurns([]);
    setLocalSeconds(0);
    setErrorMsg('');
  }

  function finishLocalCall(targetRoom, finalState = 'ended') {
    if (!targetRoom || roomRef.current !== targetRoom) return;
    roomRef.current = null;
    callerTokenRef.current = null;
    callStartedRef.current = null;
    setLiveCallAudioActive(false);
    targetRoom.localParticipant?.trackPublications?.forEach((pub) => {
      try { pub.track?.stop(); } catch {}
    });
    setRoom(null);
    setLocalLevels(null);
    setLocalStatus(finalState);
    void targetRoom.disconnect();
  }

  async function startDemoCall() {
    if (busy || roomRef.current) return;
    setBusy(true);
    setLiveCallAudioActive(true);
    setErrorMsg('');
    setLocalTurns([]);
    setLocalSeconds(0);
    setMuted(false);
    setLocalStatus('connecting');

    const nextRoom = new Room({ adaptiveStream: true });
    roomRef.current = nextRoom;
    setRoom(nextRoom);

    try {
      void nextRoom.startAudio().catch(() => {});
      const invRes = await api('/api/operator/invites', session.token, {
        method: 'POST',
        body: { scenario: 'delivery', provider: 'Gemini Live' },
      });
      const invJson = await invRes.json();
      const ticket = invJson.codes.caller.link.split('#invite=')[1];
      const exRes = await api('/api/exchange', null, {
        method: 'POST',
        body: { ticket },
      });
      const grant = await exRes.json();
      callerTokenRef.current = grant.token;

      const joinRes = await api('/api/caller/join', grant.token, {
        method: 'POST',
        body: {},
      });
      const { serverUrl, participantToken } = await joinRes.json();
      if (roomRef.current !== nextRoom) return;

      nextRoom.on(RoomEvent.Disconnected, () => finishLocalCall(nextRoom, 'ended'));
      nextRoom.on(RoomEvent.ParticipantDisconnected, (participant) => {
        if (participant.isAgent) finishLocalCall(nextRoom, 'ended');
      });

      const handlePayload = (raw) => {
        if (!raw || roomRef.current !== nextRoom) return;
        let msg;
        try { msg = JSON.parse(raw); } catch { return; }
        if (msg.state && stateLabel[msg.state]) {
          if (msg.state === 'ended' || msg.state === 'unavailable') {
            if (msg.state === 'unavailable' && msg.message) setErrorMsg(msg.message);
            finishLocalCall(nextRoom, msg.state);
            return;
          }
          setLocalStatus(msg.state);
        }
        if (msg.turn) {
          setLocalTurns((prev) =>
            prev.some((t) => t.index === msg.turn.index)
              ? prev
              : [...prev, msg.turn].sort((a, b) => a.index - b.index)
          );
        }
      };

      nextRoom.on(RoomEvent.DataReceived, (bytes, participant, _kind, topic) => {
        if (participant?.isAgent && topic === 'voice.status') {
          handlePayload(new TextDecoder().decode(bytes));
        }
      });
      nextRoom.on(RoomEvent.ParticipantAttributesChanged, (attrs, participant) => {
        if (participant.isAgent) {
          handlePayload(attrs['voice.terminal'] || attrs['voice.status']);
        }
      });

      await nextRoom.connect(serverUrl, participantToken, { maxRetries: 1, websocketTimeout: 8000 });
      if (roomRef.current !== nextRoom) { await nextRoom.disconnect(); return; }

      if (audioPrefs.speakerDeviceId) {
        void nextRoom.switchActiveDevice('audiooutput', audioPrefs.speakerDeviceId).catch(() => {});
      }

      await nextRoom.localParticipant.setMicrophoneEnabled(true, {
        ...(audioPrefs.micDeviceId ? { deviceId: audioPrefs.micDeviceId } : {}),
        echoCancellation: audioPrefs.echoCancellation,
        noiseSuppression: audioPrefs.noiseSuppression,
        autoGainControl: true,
      });
      callStartedRef.current = performance.now();
      setLocalStatus('answering');
      void nextRoom.localParticipant.publishData(new Uint8Array([1]), { reliable: true, topic: 'voice.sync' }).catch(() => {});
    } catch (err) {
      if (err.status === 401) expired();
      else setErrorMsg(err.message || 'Could not start the call. Check microphone permissions.');
      finishLocalCall(nextRoom, 'unavailable');
    } finally {
      setBusy(false);
    }
  }

  async function toggleMute() {
    const activeRoom = roomRef.current;
    if (!activeRoom) return;
    try {
      await activeRoom.localParticipant.setMicrophoneEnabled(muted, {
        ...(audioPrefs.micDeviceId ? { deviceId: audioPrefs.micDeviceId } : {}),
        echoCancellation: audioPrefs.echoCancellation,
        noiseSuppression: audioPrefs.noiseSuppression,
        autoGainControl: true,
      });
      setMuted(!muted);
    } catch {
      setErrorMsg('Could not update microphone state.');
    }
  }

  async function openQrModal() {
    setErrorMsg('');
    setQrOpen(true);
    try {
      const res = await api('/api/operator/invites', session.token, {
        method: 'POST',
        body: { scenario: 'delivery', provider: 'Gemini Live' },
      });
      setQrData(await res.json());
    } catch (err) {
      if (err.status === 401) expired();
      else setErrorMsg(err.message);
    }
  }

  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else if (shellRef.current?.requestFullscreen) await shellRef.current.requestFullscreen();
    } catch {
      setErrorMsg('Fullscreen is unavailable in this browser.');
    }
  }

  const qrLink = qrData?.codes?.caller?.link || '';
  let isLoopbackQr = true;
  if (qrLink) {
    try {
      const u = new URL(qrLink);
      isLoopbackQr = ['127.0.0.1', 'localhost', '::1'].includes(u.hostname) || u.protocol !== 'https:';
    } catch {}
  }

  return (
    <div className="demo-shell" ref={shellRef}>
      {room && (
        <RoomContext.Provider value={room}>
          <RoomAudioRenderer />
        </RoomContext.Provider>
      )}

      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <IconPhone />
          </div>
          <div className="brand-text">
            <h1>Personal Call Assistant</h1>
            <div className="subscriber-line">
              <span className="sub-name">{subscriberName}</span>
              <span className="dot" aria-hidden="true">·</span>
              <span className="sub-avail">
                {assistantEnabled ? 'Unavailable · Assistant active' : 'Assistant disabled'}
              </span>
            </div>
          </div>
        </div>

        <div className="top-actions">
          {!isLocalActive ? (
            <button type="button" className="btn btn-primary" onClick={() => void startDemoCall()} disabled={busy}>
              <IconPhone />
              <span>{busy ? 'Starting…' : 'Start Demo Call'}</span>
            </button>
          ) : (
            <button type="button" className="btn btn-danger" onClick={() => finishLocalCall(roomRef.current, 'ended')}>
              <IconPhoneOff />
              <span>End Call</span>
            </button>
          )}
          <button type="button" className="btn btn-secondary" onClick={() => void openQrModal()}>
            <IconQrCode />
            <span>Join by QR</span>
          </button>
          <button
            type="button"
            className="btn btn-icon"
            onClick={() => setSettingsOpen(true)}
            title="Settings"
            aria-label="Settings"
          >
            <IconSettings />
          </button>
        </div>
      </header>

      {errorMsg && (
        <div className="alert-banner" role="alert">
          <span>{errorMsg}</span>
          <button type="button" className="icon-close" onClick={() => setErrorMsg('')} aria-label="Dismiss">
            <IconClose />
          </button>
        </div>
      )}

      <main className="demo-grid">
        <section className="left-col">
          <div className="card call-card">
            <div className="call-status-row">
              <div className="status-left">
                <span className={`status-pill ${isCallActive ? 'is-live' : callPhase === 'Call ended' ? 'is-ended' : callPhase === 'Unavailable' ? 'is-error' : ''}`}>
                  <span className="status-dot" aria-hidden="true" />
                  {callPhase}
                </span>
                <span className="timer">{formatDuration(displaySeconds)}</span>
              </div>

              {isLocalActive && (
                <div className="inline-controls">
                  <button
                    type="button"
                    className={`btn btn-sm ${muted ? 'is-muted' : 'btn-secondary'}`}
                    onClick={() => void toggleMute()}
                    aria-pressed={muted}
                  >
                    {muted ? <IconMicOff /> : <IconMic />}
                    <span>{muted ? 'Unmute' : 'Mute'}</span>
                  </button>
                </div>
              )}
            </div>

            <Waveform samples={sessionLive?.wave} active={isCallActive} localLevels={localLevels} />
          </div>

          <div className="card chat-card">
            <div className="card-head">
              <h2>Conversation</h2>
            </div>
            <div className="chat-scroll" aria-live="polite">
              {displayTurns.length ? (
                <div className="chat-list">
                  {displayTurns.map((turn, idx) => (
                    <div key={turn.index ?? idx} className={`bubble-row ${turn.role === 'caller' ? 'is-caller' : 'is-assistant'}`}>
                      <div className="bubble">
                        <span className="bubble-role">{turn.role === 'caller' ? 'Caller' : 'Assistant'}</span>
                        <p>{turn.text}</p>
                      </div>
                    </div>
                  ))}
                  <div ref={chatEndRef} />
                </div>
              ) : (
                <div className="chat-empty">
                  <p>Click <strong>Start Demo Call</strong> or scan <strong>Join by QR</strong> to begin a live voice call.</p>
                </div>
              )}
            </div>
          </div>
        </section>

        <aside className="right-col">
          <MessageCard message={sessionDeliveredMessage} />
          <InboxCard
            subscriber={subscriberName}
            messages={sessionMessages}
            schedulingRequests={data?.schedulingRequests || []}
            session={session}
            api={api}
            expired={expired}
          />
        </aside>
      </main>

      <footer className="demo-footer">
        Personal Call Assistant · AI Call Screening & Message Capture · Simulated carrier routing and SMS
      </footer>

      {qrOpen && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Join by QR">
          <div className="modal-card">
            <div className="modal-head">
              <h2>Join by QR</h2>
              <button type="button" className="icon-close" onClick={() => setQrOpen(false)} aria-label="Close">
                <IconClose />
              </button>
            </div>
            {qrData ? (
              <div className="qr-body">
                <p className={`mode-pill ${isLoopbackQr ? 'is-warn' : 'is-ok'}`}>
                  {isLoopbackQr ? 'Desktop-only mode (loopback 127.0.0.1)' : 'Same-network Mobile Ready (HTTPS + WSS)'}
                </p>
                <p className="qr-desc">
                  {isLoopbackQr
                    ? `Opens caller interface on this computer for ${subscriberName}. External phones require a configured HTTPS origin & WSS LiveKit endpoint.`
                    : `Scan with a phone on the same Wi-Fi to call ${subscriberName} directly.`}
                </p>
                <img className="qr-img" src={qrData.codes.caller.image} alt="QR code for caller" />
                <a className="qr-link" href={qrData.codes.caller.link} target="_blank" rel="noopener noreferrer">
                  Open caller interface in new tab
                </a>
                {!isLoopbackQr && (() => {
                  try {
                    const host = new URL(qrData.codes.caller.link).hostname;
                    return (
                      <a className="meta-line" href={`http://${host}:8772/ca.crt`} target="_blank" rel="noopener noreferrer">
                        First time on phone? Install Wi-Fi HTTPS Certificate
                      </a>
                    );
                  } catch { return null; }
                })()}
              </div>
            ) : (
              <p className="empty-copy">Generating QR code…</p>
            )}
          </div>
        </div>
      )}

      <SettingsDrawer
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        session={session}
        api={api}
        expired={expired}
        audioPrefs={audioPrefs}
        onSaveAudioPrefs={handleSaveAudioPrefs}
        onStartFreshDemo={startFreshDemo}
        onResetConversation={resetCurrentConversation}
        onSubscriberChanged={(name) => {
          setSubscriberOverride(name);
          setQrData(null);
        }}
        onToggleFullscreen={() => void toggleFullscreen()}
        isFullscreen={isFullscreen}
        isCallActive={isCallActive}
      />
    </div>
  );
}
