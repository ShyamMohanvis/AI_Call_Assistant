import React, { useEffect, useRef, useState } from 'react';
import { SchedulingPanel } from './scheduling-panel.jsx';

const VOICE_OPTIONS_GEMINI = ['Kore', 'Aoede', 'Leda', 'Zephyr'];
const VOICE_OPTIONS_GROQ = ['hannah', 'autumn', 'diana'];

export function SettingsDrawer({
  open,
  onClose,
  session,
  api,
  expired,
  audioPrefs,
  onSaveAudioPrefs,
  onStartFreshDemo,
  onResetConversation,
  onSubscriberChanged,
  onToggleFullscreen,
  isFullscreen,
  isCallActive,
}) {
  const [tab, setTab] = useState('ai');
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState({ type: '', text: '' });

  // AI Services state
  const [aiCfg, setAiCfg] = useState(null);
  const [geminiKeyInput, setGeminiKeyInput] = useState('');
  const [groqKeyInput, setGroqKeyInput] = useState('');
  const [geminiTest, setGeminiTest] = useState(null);
  const [groqTest, setGroqTest] = useState(null);
  const [testingProvider, setTestingProvider] = useState('');

  // Subscriber state
  const [subData, setSubData] = useState(null);
  const [subMessages, setSubMessages] = useState([]);

  // Audio state
  const [mics, setMics] = useState([]);
  const [speakers, setSpeakers] = useState([]);
  const [micLevel, setMicLevel] = useState(0);
  const [micTesting, setMicTesting] = useState(false);
  const [micRecordingUrl, setMicRecordingUrl] = useState('');
  const [speakerMsg, setSpeakerMsg] = useState('');
  const micStreamRef = useRef(null);
  const micCtxRef = useRef(null);
  const micRafRef = useRef(null);

  // Demo controls & QR state
  const [networkInfo, setNetworkInfo] = useState(null);
  const [readiness, setReadiness] = useState(null);
  const [micReady, setMicReady] = useState(false);
  const [qrBundle, setQrBundle] = useState(null);
  const [confirmClearHistory, setConfirmClearHistory] = useState(false);

  // Advanced state
  const [advancedData, setAdvancedData] = useState(null);

  const loadAll = async () => {
    setLoading(true);
    setNotice({ type: '', text: '' });
    try {
      const [settingsRes, snapRes] = await Promise.all([
        api('/api/operator/settings', session.token),
        api('/api/snapshot', session.token),
      ]);
      const s = await settingsRes.json();
      const snap = await snapRes.json();
      setAiCfg(s.ai);
      setSubData(s.subscriber);
      setNetworkInfo(s.network);
      setReadiness(s.readiness || null);
      setSubMessages(snap.messages || []);
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    } finally {
      setLoading(false);
    }
  };

  const loadAudioDevices = async () => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      const list = await navigator.mediaDevices.enumerateDevices();
      const audioIn = list.filter((d) => d.kind === 'audioinput');
      setMics(audioIn);
      setSpeakers(list.filter((d) => d.kind === 'audiooutput'));
      setMicReady(audioIn.length > 0);
    } catch {}
  };

  useEffect(() => {
    if (!open) {
      stopMicTest();
      return;
    }
    void loadAll();
    void loadAudioDevices();
  }, [open]);

  useEffect(() => {
    if (open && tab === 'advanced') {
      void loadAdvanced();
    }
  }, [open, tab]);

  useEffect(() => () => stopMicTest(), []);

  function stopMicTest() {
    if (micRafRef.current) cancelAnimationFrame(micRafRef.current);
    micRafRef.current = null;
    if (micStreamRef.current) {
      micStreamRef.current.getTracks().forEach((t) => t.stop());
      micStreamRef.current = null;
    }
    if (micCtxRef.current) {
      void micCtxRef.current.close().catch(() => {});
      micCtxRef.current = null;
    }
    setMicTesting(false);
    setMicLevel(0);
  }

  async function startMicTest() {
    if (micTesting) {
      stopMicTest();
      return;
    }
    setMicRecordingUrl('');
    setNotice({ type: '', text: '' });
    try {
      const constraints = {
        audio: {
          ...(audioPrefs.micDeviceId ? { deviceId: { exact: audioPrefs.micDeviceId } } : {}),
          echoCancellation: audioPrefs.echoCancellation,
          noiseSuppression: audioPrefs.noiseSuppression,
          autoGainControl: true,
        },
      };
      const stream = await navigator.mediaDevices.getUserMedia(constraints);
      micStreamRef.current = stream;
      void loadAudioDevices();
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      micCtxRef.current = ctx;
      const src = ctx.createMediaStreamSource(stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      const buf = new Uint8Array(analyser.frequencyBinCount);
      setMicTesting(true);

      const tick = () => {
        if (!micStreamRef.current) return;
        analyser.getByteTimeDomainData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i++) {
          const v = (buf[i] - 128) / 128;
          sum += v * v;
        }
        const rms = Math.sqrt(sum / buf.length);
        setMicLevel(Math.min(1, rms * 3.5));
        micRafRef.current = requestAnimationFrame(tick);
      };
      tick();

      // Record a 2.5s playback sample
      if (typeof MediaRecorder !== 'undefined') {
        const chunks = [];
        const rec = new MediaRecorder(stream);
        rec.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
        rec.onstop = () => {
          const blob = new Blob(chunks, { type: rec.mimeType || 'audio/webm' });
          setMicRecordingUrl(URL.createObjectURL(blob));
        };
        rec.start();
        setTimeout(() => {
          if (rec.state !== 'inactive') rec.stop();
        }, 2500);
      }
    } catch (err) {
      stopMicTest();
      setNotice({ type: 'error', text: 'Microphone access failed: ' + (err.message || 'Check permissions') });
    }
  }

  async function loadAdvanced() {
    try {
      const res = await api('/api/operator/advanced', session.token);
      setAdvancedData(await res.json());
    } catch (err) {
      if (err.status === 401) expired();
    }
  }

  async function testSpeaker() {
    setSpeakerMsg('Playing test tone…');
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      if (audioPrefs.speakerDeviceId && typeof ctx.setSinkId === 'function') {
        await ctx.setSinkId(audioPrefs.speakerDeviceId);
      }
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(523.25, now);
      osc.frequency.setValueAtTime(659.25, now + 0.16);
      gain.gain.setValueAtTime(0.001, now);
      gain.gain.exponentialRampToValueAtTime(0.18, now + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.42);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.45);
      setTimeout(() => {
        void ctx.close().catch(() => {});
        setSpeakerMsg('Speaker playback test completed.');
      }, 500);
    } catch (err) {
      setSpeakerMsg('Speaker test failed: ' + (err.message || 'Unavailable'));
    }
  }

  async function saveAi(extra = {}) {
    setNotice({ type: '', text: '' });
    try {
      const payload = {
        routing_mode: aiCfg.routing_mode,
        gemini_enabled: aiCfg.gemini_enabled,
        groq_enabled: aiCfg.groq_enabled,
        gemini_live_model: aiCfg.gemini_live_model,
        gemini_voice: aiCfg.gemini_voice,
        groq_stt_model: aiCfg.groq_stt_model,
        groq_llm_model: aiCfg.groq_llm_model,
        groq_tts_model: aiCfg.groq_tts_model,
        groq_voice: aiCfg.groq_voice,
        ...extra,
      };
      const res = await api('/api/operator/settings/ai', session.token, { method: 'POST', body: payload });
      const updated = await res.json();
      setAiCfg((prev) => ({ ...prev, ...updated }));
      if (extra.gemini_api_key) setGeminiKeyInput('');
      if (extra.groq_api_key) setGroqKeyInput('');
      setNotice({ type: 'success', text: 'AI service settings saved.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function testProvider(provider) {
    setTestingProvider(provider);
    setNotice({ type: '', text: '' });
    try {
      // Save current toggles/models first so test uses the latest selections
      await saveAi();
      const res = await api('/api/operator/settings/ai/test', session.token, {
        method: 'POST',
        body: { provider },
      });
      const result = await res.json();
      if (provider === 'gemini') setGeminiTest(result);
      else setGroqTest(result);
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    } finally {
      setTestingProvider('');
    }
  }

  async function saveSubscriber(nextId = null) {
    setNotice({ type: '', text: '' });
    try {
      const targetId = nextId || subData.id;
      const body = nextId
        ? { subscriber_id: targetId }
        : { subscriber_id: targetId, preferences: subData.preferences };
      const res = await api('/api/operator/settings/subscriber', session.token, { method: 'POST', body });
      const updated = await res.json();
      setSubData((prev) => ({
        ...prev,
        id: updated.subscriber_id,
        name: updated.name,
        preferences: updated.preferences,
      }));
      const snapRes = await api('/api/snapshot', session.token);
      const snap = await snapRes.json();
      setSubMessages(snap.messages || []);
      onSubscriberChanged?.(updated.name);
      setNotice({ type: 'success', text: 'Subscriber settings updated.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function modifyMessage(id, method, body) {
    try {
      await api('/api/operator/messages/' + id, session.token, { method, body });
      const snapRes = await api('/api/snapshot', session.token);
      const snap = await snapRes.json();
      setSubMessages(snap.messages || []);
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function generateQRs() {
    setNotice({ type: '', text: '' });
    try {
      const res = await api('/api/operator/invites', session.token, {
        method: 'POST',
        body: { scenario: 'delivery', provider: 'Gemini Live' },
      });
      setQrBundle(await res.json());
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function resetDemoScope(scope) {
    setNotice({ type: '', text: '' });
    try {
      await api('/api/operator/demo/reset', session.token, {
        method: 'POST',
        body: scope === 'fictional_history' ? { scope, confirm: true } : { scope },
      });
      setConfirmClearHistory(false);
      if (scope === 'conversation') {
        onResetConversation?.();
        setNotice({ type: 'success', text: 'Current conversation reset. Historical records preserved.' });
      } else {
        setSubMessages([]);
        onStartFreshDemo?.();
        setNotice({ type: 'success', text: 'Fictional demonstration history cleared.' });
      }
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  if (!open) return null;

  return (
    <div className="settings-backdrop" role="dialog" aria-modal="true" aria-label="Settings">
      <div className="settings-panel">
        <header className="settings-head">
          <div>
            <h2>Settings &amp; Administration</h2>
            <p className="settings-sub">Configure AI providers, subscriber preferences, audio devices, and demo state.</p>
          </div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onClose}>
            Back to Demo
          </button>
        </header>

        {readiness && (
          <div className="readiness-strip" aria-label="Demo Readiness">
            <span className="readiness-title">Demo Readiness</span>
            <span className={`readiness-pill ${readiness.voiceServices ? 'is-ok' : 'is-bad'}`}>
              Voice Services: {readiness.voiceServices ? 'Operational' : 'Unavailable'}
            </span>
            <span className={`readiness-pill ${micReady ? 'is-ok' : 'is-warn'}`}>
              Microphone: {micReady ? 'Detected' : 'Check device'}
            </span>
            <span className={`readiness-pill ${readiness.mobileConnectivity ? 'is-ok' : 'is-warn'}`}>
              Mobile HTTPS/WSS: {readiness.mobileConnectivity ? 'Operational' : 'Desktop-only'}
            </span>
            <span className={`readiness-pill ${readiness.subscriberDelivery ? 'is-ok' : 'is-bad'}`}>
              Subscriber Delivery: {readiness.subscriberDelivery ? 'Operational' : 'Unavailable'}
            </span>
          </div>
        )}

        <nav className="settings-tabs" aria-label="Settings sections">
          {[
            ['ai', 'AI Services'],
            ['subscriber', 'Subscriber'],
            ['scheduling', 'Scheduling'],
            ['audio', 'Audio'],
            ['demo', 'Demo Controls'],
            ['advanced', 'Advanced'],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              className={`tab-btn ${tab === id ? 'is-active' : ''}`}
              onClick={() => setTab(id)}
            >
              {label}
            </button>
          ))}
        </nav>

        {notice.text && (
          <div className={`settings-notice ${notice.type === 'error' ? 'is-error' : 'is-success'}`} role="status">
            {notice.text}
          </div>
        )}

        <div className="settings-body">
          {loading && <p className="empty-copy">Loading settings…</p>}

          {!loading && tab === 'ai' && aiCfg && (
            <div className="settings-section">
              <div className="subcard">
                <label className="field-label" htmlFor="routing-select">Provider routing</label>
                <select
                  id="routing-select"
                  className="input"
                  value={aiCfg.routing_mode}
                  onChange={(e) => {
                    const nextMode = e.target.value;
                    let g = aiCfg.gemini_enabled;
                    let q = aiCfg.groq_enabled;
                    if (nextMode === 'Gemini only') { g = true; q = false; }
                    else if (nextMode === 'Groq only') { g = false; q = true; }
                    else if (nextMode === 'Both disabled (Offline demonstration)') { g = false; q = false; }
                    else { g = true; q = true; }
                    setAiCfg({ ...aiCfg, routing_mode: nextMode, gemini_enabled: g, groq_enabled: q });
                  }}
                >
                  {aiCfg.routing_modes.map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
              </div>

              <div className="two-col">
                <div className="subcard">
                  <div className="subcard-head">
                    <h3>Gemini Live</h3>
                    <label className="switch-row">
                      <input
                        type="checkbox"
                        checked={Boolean(aiCfg.gemini_enabled)}
                        onChange={(e) => {
                          const enabled = e.target.checked;
                          const nextMode = !enabled && !aiCfg.groq_enabled
                            ? 'Both disabled (Offline demonstration)'
                            : !enabled ? 'Groq only'
                            : aiCfg.groq_enabled ? 'Gemini primary, Groq backup' : 'Gemini only';
                          setAiCfg({ ...aiCfg, gemini_enabled: enabled, routing_mode: nextMode });
                        }}
                      />
                      <span>{aiCfg.gemini_enabled ? 'Enabled' : 'Disabled'}</span>
                    </label>
                  </div>
                  <p className="meta-line">Key: <strong>{aiCfg.gemini_key_status}</strong></p>
                  <div className="key-row">
                    <input
                      type="password"
                      className="input"
                      placeholder="Replace Gemini API key"
                      value={geminiKeyInput}
                      onChange={(e) => setGeminiKeyInput(e.target.value)}
                    />
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={!geminiKeyInput.trim()}
                      onClick={() => void saveAi({ gemini_api_key: geminiKeyInput.trim() })}
                    >
                      Save key
                    </button>
                  </div>
                  <label className="field-label" htmlFor="gemini-model">Model</label>
                  <input
                    id="gemini-model"
                    className="input"
                    value={aiCfg.gemini_live_model}
                    onChange={(e) => setAiCfg({ ...aiCfg, gemini_live_model: e.target.value })}
                  />
                  <label className="field-label" htmlFor="gemini-voice">Voice</label>
                  <select
                    id="gemini-voice"
                    className="input"
                    value={aiCfg.gemini_voice || 'Kore'}
                    onChange={(e) => setAiCfg({ ...aiCfg, gemini_voice: e.target.value })}
                  >
                    {VOICE_OPTIONS_GEMINI.map((v) => <option key={v} value={v}>{v}</option>)}
                  </select>
                  <div className="action-row">
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={testingProvider === 'gemini'}
                      onClick={() => void testProvider('gemini')}
                    >
                      {testingProvider === 'gemini' ? 'Testing…' : 'Test Gemini Connection'}
                    </button>
                    {geminiTest && (
                      <span className={`test-badge ${geminiTest.ok ? 'is-ok' : 'is-bad'}`}>
                        {geminiTest.status}: {geminiTest.detail}
                      </span>
                    )}
                  </div>
                </div>

                <div className="subcard">
                  <div className="subcard-head">
                    <h3>Groq</h3>
                    <label className="switch-row">
                      <input
                        type="checkbox"
                        checked={Boolean(aiCfg.groq_enabled)}
                        onChange={(e) => {
                          const enabled = e.target.checked;
                          const nextMode = !enabled && !aiCfg.gemini_enabled
                            ? 'Both disabled (Offline demonstration)'
                            : !enabled ? 'Gemini only'
                            : aiCfg.gemini_enabled ? aiCfg.routing_mode : 'Groq only';
                          setAiCfg({ ...aiCfg, groq_enabled: enabled, routing_mode: nextMode });
                        }}
                      />
                      <span>{aiCfg.groq_enabled ? 'Enabled' : 'Disabled'}</span>
                    </label>
                  </div>
                  <p className="meta-line">Key: <strong>{aiCfg.groq_key_status}</strong></p>
                  <div className="key-row">
                    <input
                      type="password"
                      className="input"
                      placeholder="Replace Groq API key"
                      value={groqKeyInput}
                      onChange={(e) => setGroqKeyInput(e.target.value)}
                    />
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={!groqKeyInput.trim()}
                      onClick={() => void saveAi({ groq_api_key: groqKeyInput.trim() })}
                    >
                      Save key
                    </button>
                  </div>
                  <label className="field-label" htmlFor="groq-stt">STT model</label>
                  <input
                    id="groq-stt"
                    className="input"
                    value={aiCfg.groq_stt_model}
                    onChange={(e) => setAiCfg({ ...aiCfg, groq_stt_model: e.target.value })}
                  />
                  <label className="field-label" htmlFor="groq-llm">Conversation model</label>
                  <input
                    id="groq-llm"
                    className="input"
                    value={aiCfg.groq_llm_model}
                    onChange={(e) => setAiCfg({ ...aiCfg, groq_llm_model: e.target.value })}
                  />
                  <label className="field-label" htmlFor="groq-tts">Speech model</label>
                  <input
                    id="groq-tts"
                    className="input"
                    value={aiCfg.groq_tts_model}
                    onChange={(e) => setAiCfg({ ...aiCfg, groq_tts_model: e.target.value })}
                  />
                  <label className="field-label" htmlFor="groq-voice">Voice</label>
                  <select
                    id="groq-voice"
                    className="input"
                    value={aiCfg.groq_voice || 'hannah'}
                    onChange={(e) => setAiCfg({ ...aiCfg, groq_voice: e.target.value })}
                  >
                    {VOICE_OPTIONS_GROQ.map((v) => <option key={v} value={v}>{v}</option>)}
                  </select>
                  <div className="action-row">
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={testingProvider === 'groq'}
                      onClick={() => void testProvider('groq')}
                    >
                      {testingProvider === 'groq' ? 'Testing…' : 'Test Groq Connection'}
                    </button>
                    {groqTest && (
                      <span className={`test-badge ${groqTest.ok ? 'is-ok' : 'is-bad'}`}>
                        {groqTest.status}: {groqTest.detail}
                      </span>
                    )}
                  </div>
                </div>
              </div>

              <div className="settings-footer-actions">
                <button type="button" className="btn btn-primary" onClick={() => void saveAi()}>
                  Save AI Settings
                </button>
              </div>
            </div>
          )}

          {!loading && tab === 'subscriber' && subData && (
            <div className="settings-section">
              <div className="two-col">
                <div className="subcard">
                  <h3>Subscriber Profile</h3>
                  <label className="field-label" htmlFor="sub-select">Selected subscriber</label>
                  <select
                    id="sub-select"
                    className="input"
                    disabled={isCallActive}
                    value={subData.id}
                    onChange={(e) => void saveSubscriber(e.target.value)}
                  >
                    {Object.entries(subData.all).map(([id, name]) => (
                      <option key={id} value={id}>{name}</option>
                    ))}
                  </select>
                  <label className="switch-row" style={{ marginTop: 12 }}>
                    <input
                      type="checkbox"
                      checked={Boolean(subData.preferences.enabled)}
                      onChange={(e) => setSubData({
                        ...subData,
                        preferences: { ...subData.preferences, enabled: e.target.checked },
                      })}
                    />
                    <span>Assistant {subData.preferences.enabled ? 'enabled' : 'disabled'}</span>
                  </label>
                  <label className="field-label" htmlFor="sub-greeting">Custom English greeting (optional)</label>
                  <textarea
                    id="sub-greeting"
                    className="input"
                    rows={2}
                    placeholder="Leave blank to use standard assistant greeting"
                    value={subData.preferences.greeting || ''}
                    onChange={(e) => setSubData({
                      ...subData,
                      preferences: { ...subData.preferences, greeting: e.target.value },
                    })}
                  />
                  <label className="field-label">Call forwarding availability</label>
                  <div className="check-group">
                    {['No answer', 'Busy', 'Unreachable'].map((cond) => {
                      const list = subData.preferences.forwarding || [];
                      const checked = list.includes(cond);
                      return (
                        <label key={cond} className="switch-row">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) => {
                              const next = e.target.checked
                                ? [...list, cond]
                                : list.filter((x) => x !== cond);
                              setSubData({
                                ...subData,
                                preferences: { ...subData.preferences, forwarding: next },
                              });
                            }}
                          />
                          <span>{cond}</span>
                        </label>
                      );
                    })}
                  </div>
                  <div style={{ marginTop: 14 }}>
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => void saveSubscriber()}>
                      Save Subscriber Settings
                    </button>
                  </div>
                </div>

                <div className="subcard">
                  <h3>{subData.name} — Historical Inbox ({subMessages.length})</h3>
                  {subMessages.length ? (
                    <ul className="admin-inbox-list">
                      {subMessages.map((m) => (
                        <li key={m.id} className="admin-inbox-item">
                          <div className="inbox-item-top">
                            <strong>{m.name || 'Caller'}</strong>
                            <span>{m.read ? 'Read' : 'Unread'}</span>
                          </div>
                          <p>{m.summary}</p>
                          <div className="action-row">
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              onClick={() => void modifyMessage(m.id, 'PATCH', { read: !m.read })}
                            >
                              {m.read ? 'Mark unread' : 'Mark read'}
                            </button>
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              onClick={() => void modifyMessage(m.id, 'DELETE')}
                            >
                              Delete
                            </button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="empty-copy">No stored messages for this subscriber.</p>
                  )}
                </div>
              </div>
            </div>
          )}

          {!loading && tab === 'scheduling' && (
            <SchedulingPanel session={session} api={api} expired={expired} setNotice={setNotice} />
          )}

          {tab === 'audio' && (
            <div className="settings-section">
              <div className="two-col">
                <div className="subcard">
                  <h3>Devices &amp; Processing</h3>
                  <label className="field-label" htmlFor="mic-select">Microphone</label>
                  <select
                    id="mic-select"
                    className="input"
                    value={audioPrefs.micDeviceId}
                    onChange={(e) => onSaveAudioPrefs({ ...audioPrefs, micDeviceId: e.target.value })}
                  >
                    <option value="">System default microphone</option>
                    {mics.map((d, i) => (
                      <option key={d.deviceId || i} value={d.deviceId}>{d.label || `Microphone ${i + 1}`}</option>
                    ))}
                  </select>
                  <label className="field-label" htmlFor="spk-select">Speaker</label>
                  <select
                    id="spk-select"
                    className="input"
                    value={audioPrefs.speakerDeviceId}
                    onChange={(e) => onSaveAudioPrefs({ ...audioPrefs, speakerDeviceId: e.target.value })}
                  >
                    <option value="">System default speaker</option>
                    {speakers.map((d, i) => (
                      <option key={d.deviceId || i} value={d.deviceId}>{d.label || `Speaker ${i + 1}`}</option>
                    ))}
                  </select>
                  <div className="check-group" style={{ marginTop: 12 }}>
                    <label className="switch-row">
                      <input
                        type="checkbox"
                        checked={audioPrefs.noiseSuppression}
                        onChange={(e) => onSaveAudioPrefs({ ...audioPrefs, noiseSuppression: e.target.checked })}
                      />
                      <span>Noise suppression</span>
                    </label>
                    <label className="switch-row">
                      <input
                        type="checkbox"
                        checked={audioPrefs.echoCancellation}
                        onChange={(e) => onSaveAudioPrefs({ ...audioPrefs, echoCancellation: e.target.checked })}
                      />
                      <span>Echo cancellation</span>
                    </label>
                  </div>
                </div>

                <div className="subcard">
                  <h3>Live Audio Checks</h3>
                  <div className="action-row">
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => void startMicTest()}>
                      {micTesting ? 'Stop Microphone Test' : 'Test Microphone'}
                    </button>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => void testSpeaker()}>
                      Test Speaker Playback
                    </button>
                  </div>
                  <div className="mic-meter-wrap">
                    <span className="meta-line">Real microphone input level</span>
                    <div className="mic-meter-track">
                      <div className="mic-meter-fill" style={{ width: `${Math.round(micLevel * 100)}%` }} />
                    </div>
                  </div>
                  {micRecordingUrl && (
                    <div style={{ marginTop: 10 }}>
                      <span className="meta-line">Recorded 2.5s sample:</span>
                      <audio controls src={micRecordingUrl} style={{ width: '100%', marginTop: 4 }} />
                    </div>
                  )}
                  {speakerMsg && <p className="meta-line" style={{ marginTop: 8 }}>{speakerMsg}</p>}
                </div>
              </div>
            </div>
          )}

          {tab === 'demo' && (
            <div className="settings-section">
              <div className="two-col">
                <div className="subcard">
                  <h3>Session &amp; Display</h3>
                  <div className="stack-actions">
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        onStartFreshDemo?.();
                        setNotice({ type: 'success', text: 'Started a fresh demo view. Historical records preserved.' });
                      }}
                    >
                      Start fresh demo
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => void resetDemoScope('conversation')}
                    >
                      Reset current conversation
                    </button>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={onToggleFullscreen}>
                      {isFullscreen ? 'Exit fullscreen' : 'Enter fullscreen mode'}
                    </button>
                  </div>
                  <hr className="sep" />
                  {!confirmClearHistory ? (
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() => setConfirmClearHistory(true)}
                    >
                      Clear fictional demonstration history…
                    </button>
                  ) : (
                    <div className="confirm-box">
                      <p>Delete all fictional demo calls and inbox messages?</p>
                      <div className="action-row">
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() => void resetDemoScope('fictional_history')}
                        >
                          Confirm clear history
                        </button>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => setConfirmClearHistory(false)}
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  )}
                </div>

                <div className="subcard">
                  <h3>QR Invitations &amp; Network Mode</h3>
                  {networkInfo && (
                    <p className={`mode-pill ${networkInfo.mobileReady ? 'is-ok' : 'is-warn'}`}>
                      {networkInfo.modeLabel}
                    </p>
                  )}
                  {networkInfo?.caDownloadUrl && (
                    <p className="meta-line">
                      Phone TLS trust (optional first-time install):{' '}
                      <a href={networkInfo.caDownloadUrl} target="_blank" rel="noopener noreferrer">
                        Download Local CA Certificate
                      </a>
                    </p>
                  )}
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => void generateQRs()}>
                    Generate fresh Caller &amp; Subscriber QR
                  </button>
                  {qrBundle && (
                    <div className="qr-pair">
                      <div>
                        <h4>Caller QR</h4>
                        <img src={qrBundle.codes.caller.image} alt="Caller QR" className="qr-mini" />
                        <a href={qrBundle.codes.caller.link} target="_blank" rel="noopener noreferrer">Open Caller Link</a>
                      </div>
                      <div>
                        <h4>Subscriber Inbox QR</h4>
                        <img src={qrBundle.codes.subscriber.image} alt="Subscriber QR" className="qr-mini" />
                        <a href={qrBundle.codes.subscriber.link} target="_blank" rel="noopener noreferrer">Open Subscriber Link</a>
                      </div>
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}

          {tab === 'advanced' && (
            <div className="settings-section">
              {!advancedData ? (
                <p className="empty-copy">Loading diagnostics…</p>
              ) : (
                <>
                  <div className="metrics-grid">
                    <div className="metric-box"><span>Calls handled</span><strong>{advancedData.metrics.calls}</strong></div>
                    <div className="metric-box"><span>Confirmed</span><strong>{advancedData.metrics.confirmed}</strong></div>
                    <div className="metric-box"><span>Avg duration</span><strong>{advancedData.metrics.avg_duration_s} s</strong></div>
                    <div className="metric-box"><span>Avg latency</span><strong>{advancedData.metrics.avg_latency_s} s</strong></div>
                  </div>
                  <div className="two-col">
                    <div className="subcard">
                      <h3>Service Availability &amp; Diagnostics</h3>
                      <p className="meta-line">Primary (Gemini): <strong>{advancedData.availability.primary}</strong></p>
                      <p className="meta-line">Backup (Groq): <strong>{advancedData.availability.backup}</strong></p>
                      <p className="meta-line">LiveKit endpoint: <strong>{advancedData.availability.livekit}</strong></p>
                      <p className="meta-line">Failover rehearsal: <strong>{advancedData.availability.rehearsal ? 'Enabled' : 'Disabled'}</strong></p>
                      <div style={{ marginTop: 10 }}>
                        <a href="http://127.0.0.1:8501/?admin=1" target="_blank" rel="noopener noreferrer" className="btn btn-secondary btn-sm">
                          Open Full Operator Console ↗
                        </a>
                      </div>
                    </div>
                    <div className="subcard">
                      <h3>Simulated Carrier SMS Preview</h3>
                      {advancedData.sms_previews.length ? (
                        <ul className="sms-list">
                          {advancedData.sms_previews.map((s) => (
                            <li key={s.id}><strong>{s.caller}</strong>: {s.text}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="empty-copy">No confirmed messages for SMS preview yet.</p>
                      )}
                    </div>
                  </div>
                  <div className="subcard">
                    <h3>Recent Worker &amp; Error Logs</h3>
                    <pre className="log-box">{advancedData.logs.length ? advancedData.logs.join('\n') : 'No recent log entries.'}</pre>
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
