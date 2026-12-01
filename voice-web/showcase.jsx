import React, { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './showcase.css';
import { setLiveCallAudioActive, speakOnDevice } from './device-speech.js';
import './operator-stage.css';
import { Operator } from './operator-stage.jsx';

const CallApp = lazy(() => import('./call.jsx').then((module) => ({default: module.CallApp})));
const route = location.pathname.split('/').at(-1);
const SESSION = 'mtn-showcase-' + route;
async function api(path, token, {method = 'GET', body, signal} = {}) {
  const response = await fetch(path, {
    method, signal, cache: 'no-store', credentials: 'same-origin',
    headers: {...(token ? {Authorization: 'Bearer ' + token} : {}),
      ...(body === undefined ? {} : {'Content-Type': 'application/json'})},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const details = await response.json().catch(() => ({}));
    const error = new Error(typeof details.detail === 'string' ? details.detail : 'Request failed. Please try again.');
    error.status = response.status;
    throw error;
  }
  return response;
}

function useUpdates(token, onExpired) {
  const [data, setData] = useState(null);
  const [connection, setConnection] = useState('Connecting');
  useEffect(() => {
    if (!token) return;
    const scope = new AbortController();
    async function listen() {
      while (!scope.signal.aborted) {
        try {
          const response = await api('/api/events', token, {signal: scope.signal});
          setConnection('Updates connected');
          const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
          let remaining = '';
          try {
            while (!scope.signal.aborted) {
              const {value, done} = await reader.read();
              if (done) break;
              remaining += value;
              const packets = remaining.split('\n\n');
              remaining = packets.pop();
              for (const packet of packets) {
                if (packet.startsWith('event: expired')) { onExpired(); return; }
                if (packet.startsWith('data: ')) setData(JSON.parse(packet.slice(6)));
              }
            }
          } finally { await reader.cancel().catch(() => {}); }
        } catch (error) {
          if (error.status === 401) { onExpired(); return; }
        }
        if (!scope.signal.aborted) {
          setConnection('Reconnecting to updates');
          await new Promise((resolve) => setTimeout(resolve, 1000));
        }
      }
    }
    void listen();
    return () => scope.abort();
  }, [token, onExpired]);
  return [data, connection];
}

function Inbox({session, data, expired, connection}) {
  const [status, setStatus] = useState('');
  const [alert, setAlert] = useState('');
  const seen = useRef(null);
  const noticeKey = 'mtn-message-notifications-' + session.subscriber;
  if (seen.current === null) {
    try { seen.current = new Set(JSON.parse(sessionStorage.getItem(noticeKey) || '[]')); }
    catch { seen.current = new Set(); }
  }
  useEffect(() => {
    if (!data) return;
    const additions = data.notifications.filter(({id}) => !seen.current.has(id));
    additions.forEach(({id}) => seen.current.add(id));
    if (additions.length) {
      sessionStorage.setItem(noticeKey, JSON.stringify([...seen.current].slice(-90)));
      setAlert(additions.length === 1 ? 'New confirmed message' : additions.length + ' new confirmed messages');
    }
  }, [data, noticeKey]);
  useEffect(() => () => window.speechSynthesis?.cancel(), []);
  async function modify(id, method, body) {
    setStatus('');
    try { await api('/api/messages/' + id, session.token, {method, body}); }
    catch (error) { if (error.status === 401) expired(); else setStatus(error.message); }
  }
  function readBrief(message) {
    const brief = [
      message.urgent ? 'Urgent message.' : 'Missed call message.',
      message.name ? 'Caller: ' + message.name + '.' : '',
      message.summary,
      message.callback_preference ? 'Requested callback: ' + message.callback_preference + '.' :
        message.callback_requested ? 'A callback was requested.' : '',
    ].join(' ');
    speakOnDevice(brief, (result) => setStatus('Spoken brief · ' + result));
  }
  return <main className="mobile-portal">
    <header className="mobile-heading"><p className="kicker">SUBSCRIBER INBOX</p>
      <h1>{session.name}</h1><p>Voice messages from missed calls</p></header>
    <div className="mobile-body">
      <p role="status" className="connection">{connection}</p>
      {alert && <p className="notification" aria-live="polite"><span>{alert}</span>
        <button className="quiet" onClick={() => setAlert('')}>Dismiss</button></p>}
      {status && <p role="status">{status}</p>}
      {(data?.schedulingRequests?.length > 0) && (
        <section style={{marginBottom:'1rem'}}>
          <h2 style={{fontSize:'1rem',marginBottom:'0.4rem'}}>Scheduled Meetings &amp; Requests ({data.schedulingRequests.length})</h2>
          {data.schedulingRequests.map((req) => (
            <article className="inbox-message" key={req.request_id}>
              <div className="message-meta"><span>{req.timezone}</span><span className="pill">{req.status}</span></div>
              <h3 style={{fontSize:'1rem',margin:'0.3rem 0'}}>{req.payload?.summary || 'Appointment'}</h3>
              <p className="subtle">{req.start_utc ? req.start_utc.slice(0, 16).replace('T', ' ') + ' UTC' : 'Pending clarification'}</p>
              {req.payload?.meet_link && <p><a href={req.payload.meet_link} target="_blank" rel="noopener noreferrer">Open Google Meet</a></p>}
              {req.status.startsWith('PENDING') && (
                <div className="button-row">
                  <button onClick={() => api('/api/subscriber/scheduling/requests/' + req.request_id + '/approve', session.token, {method:'POST', body:{expected_version:req.version}}).then(()=>setStatus('Approval submitted')).catch((e)=>setStatus(e.message))}>Approve &amp; Book</button>
                  <button className="quiet" onClick={() => api('/api/subscriber/scheduling/requests/' + req.request_id + '/decline', session.token, {method:'POST', body:{}}).then(()=>setStatus('Request declined')).catch((e)=>setStatus(e.message))}>Decline</button>
                </div>
              )}
            </article>
          ))}
        </section>
      )}
      {data && !data.messages.length && <div className="empty"><h2>No confirmed messages</h2><p>New messages appear here after the caller confirms them.</p></div>}
      {data?.messages.map((message) => <article className="inbox-message" key={message.id}>
        <div className="message-meta"><time dateTime={message.created_at}>
          {new Date(message.created_at).toLocaleString('en-GH', {dateStyle:'medium', timeStyle:'short', timeZone:'Africa/Accra'})} GMT
        </time><span>{message.read ? 'Read' : 'Unread'}</span></div>
        <h2>{message.name || 'Caller withheld'}</h2>
        <span className={'pill ' + (message.urgent ? 'urgent' : '')}>{message.urgent ? 'Urgent' : message.urgent === false ? 'Normal priority' : 'Priority unspecified'}</span>
        <p>{message.summary}</p>
        <p className="subtle">Callback · {message.callback_preference || (message.callback_requested === true ? 'Requested' : message.callback_requested === false ? 'Not requested' : 'Unspecified')}</p>
        <details><summary>Read transcript</summary><ol className="turns">{message.transcript.map((turn, i) => <li key={i}>
          <b>{turn.role === 'caller' ? 'Caller' : 'Assistant'}</b><span>{turn.text}</span></li>)}</ol></details>
        <div className="button-row">
          <button onClick={() => readBrief(message)}>Play spoken brief</button>
          <button onClick={() => modify(message.id, 'PATCH', {read: !message.read})}>{message.read ? 'Mark unread' : 'Mark as read'}</button>
          <button className="quiet" onClick={() => {
            if (window.confirm('Delete this message from your demo inbox?')) void modify(message.id, 'DELETE');
          }}>Delete</button>
        </div>
        <p className="subtle">{message.notification_status === 'Preview ready' ? 'Carrier SMS · simulated preview' : 'SMS preview disabled'}</p>
      </article>)}
    </div>
  </main>;
}

function Caller({session, expired}) {
  const busy = useRef(false);
  const lastSent = useRef(0);
  const timeout = useRef(null);
  useEffect(() => {
    setLiveCallAudioActive(true);
    timeout.current = setTimeout(expired, Math.max(0, session.expires * 1000 - Date.now()));
    return () => { clearTimeout(timeout.current); setLiveCallAudioActive(false); };
  }, [session.expires, expired]);
  async function join() {
    const response = await api('/api/caller/join', session.token, {method:'POST', body:{}});
    return response.json();
  }
  async function report(sample) {
    if (busy.current || performance.now() - lastSent.current < 230) return;
    busy.current = true;
    lastSent.current = performance.now();
    const level = (value) => Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
    try { await api('/api/caller/levels', session.token, {method:'POST', body:{
      caller: level(sample.caller), agent: level(sample.agent),
    }}); }
    catch (error) { if (error.status === 401) expired(); }
    finally { busy.current = false; }
  }
  return <main className="caller-page">
    <Suspense fallback={<p className="gate">Preparing the call interface…</p>}>
      <CallApp requestCredentials={join} reportLevels={report} subscriberName={session.name} mobile/>
    </Suspense>
  </main>;
}

function App() {
  const [session, setSession] = useState(null);
  const [message, setMessage] = useState('Opening secure invitation…');
  const expire = React.useCallback(() => {
    sessionStorage.removeItem(SESSION);
    setSession(null);
    setMessage('This session has expired. Ask the presenter for a new link.');
  }, []);
  useEffect(() => {
    const ticket = new URLSearchParams(location.hash.slice(1)).get('invite');
    let existing;
    try { existing = JSON.parse(sessionStorage.getItem(SESSION)); } catch {}
    const matches = existing?.role === route && existing.expires > Date.now() / 1000;
    if (!ticket) {
      if (matches) setSession(existing);
      else setMessage('An authorised invitation is required. Ask the presenter for a new link.');
      return;
    }
    history.replaceState(null, '', location.pathname);
    api('/api/exchange', null, {method:'POST', body:{ticket}}).then((response) => response.json()).then((details) => {
      if (details.role !== route) throw new Error('Open the assigned portal from the presenter’s link.');
      sessionStorage.setItem(SESSION, JSON.stringify(details));
      setSession(details);
    }).catch((error) => {
      if (matches && route === 'operator') setSession(existing);
      else setMessage(error.message);
    });
  }, []);
  return session ? session.role === 'caller' ? <Caller session={session} expired={expire}/>
    : <Connected session={session} expired={expire}/> : <main className="gate"><h1>Personal Call Assistant</h1><p role="status">{message}</p></main>;
}

function Connected({session, expired}) {
  const [data, connection] = useUpdates(session.token, expired);
  const Component = session.role === 'operator' ? Operator : Inbox;
  return <Component session={session} data={data} expired={expired} connection={connection} api={api}/>;
}

createRoot(document.getElementById('showcase-root')).render(<App/>);
