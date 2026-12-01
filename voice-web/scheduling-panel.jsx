import React, { useEffect, useState } from 'react';

const DAYS = [
  [1, 'Mon'], [2, 'Tue'], [3, 'Wed'], [4, 'Thu'], [5, 'Fri'], [6, 'Sat'], [7, 'Sun'],
];

export function SchedulingPanel({ session, api, expired, setNotice }) {
  const [data, setData] = useState(null);
  const [calendars, setCalendars] = useState([]);
  const [requests, setRequests] = useState([]);
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [scopeOpts, setScopeOpts] = useState({
    include_write_owned: true,
    include_write_all: false,
    include_tasks: true,
    include_contacts: true,
    include_gmail: true,
  });
  const [previewReq, setPreviewReq] = useState({ date_phrase: 'tomorrow', time_phrase: '15:00', duration_minutes: 30 });
  const [previewRes, setPreviewRes] = useState(null);
  const [verifyRes, setVerifyRes] = useState(null);
  const [consentUrl, setConsentUrl] = useState('');
  const [busy, setBusy] = useState(false);

  async function refresh() {
    try {
      const [sRes, rRes] = await Promise.all([
        api('/api/subscriber/scheduling/settings', session.token),
        api('/api/subscriber/scheduling/requests?limit=25', session.token),
      ]);
      setData(await sRes.json());
      const rj = await rRes.json();
      setRequests(rj.requests || []);
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  useEffect(() => {
    void refresh();
    const onMsg = (ev) => {
      if (ev.data?.type === 'pca-google-oauth') {
        setConsentUrl('');
        void refresh();
        setNotice({
          type: ev.data.ok ? 'success' : 'error',
          text: ev.data.ok ? 'Google Calendar account connected.' : (ev.data.error || 'Google authorisation cancelled.'),
        });
      }
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }, []);

  useEffect(() => {
    if (!consentUrl) return;
    let active = true;
    const timer = setInterval(async () => {
      try {
        const res = await api('/api/subscriber/scheduling/settings', session.token);
        const latest = await res.json();
        if (active && latest?.connection?.raw_status === 'CONNECTED') {
          setData(latest);
          setConsentUrl('');
          setNotice({ type: 'success', text: 'Google Calendar account connected.' });
        }
      } catch {}
    }, 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [consentUrl]);

  async function saveOAuthClient() {
    setNotice({ type: '', text: '' });
    try {
      await api('/api/subscriber/scheduling/oauth-client', session.token, {
        method: 'POST',
        body: { client_id: clientId, client_secret: clientSecret },
      });
      setClientId('');
      setClientSecret('');
      await refresh();
      setNotice({ type: 'success', text: 'Google OAuth client credentials saved securely.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function connectGoogle() {
    setNotice({ type: '', text: '' });
    setConsentUrl('');
    // Open blank window synchronously within the user click gesture so browsers allow popup navigation.
    const popup = window.open('about:blank', 'pca_google_oauth', 'width=560,height=700');
    try {
      const res = await api('/api/subscriber/scheduling/google/connect', session.token, {
        method: 'POST',
        body: scopeOpts,
      });
      const json = await res.json();
      const targetUrl = json.start_url || json.auth_url;
      setConsentUrl(targetUrl);
      if (popup && !popup.closed) {
        try {
          popup.location.replace(targetUrl);
          return;
        } catch {
          try { popup.close(); } catch {}
        }
      }
      setNotice({ type: 'info', text: 'Use Open in Chrome below so the browser keeps your Google OAuth session cookie.' });
    } catch (err) {
      if (popup && !popup.closed) {
        try { popup.close(); } catch {}
      }
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function openInSystemBrowser() {
    setNotice({ type: '', text: '' });
    try {
      const res = await api('/api/subscriber/scheduling/google/open-browser', session.token, {
        method: 'POST',
        body: scopeOpts,
      });
      const json = await res.json();
      setConsentUrl(json.start_url || '');
      setNotice({ type: 'info', text: 'Opened Google consent in your desktop browser. Approve access there; this panel will refresh automatically.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function disconnectGoogle() {
    setNotice({ type: '', text: '' });
    try {
      await api('/api/subscriber/scheduling/google/disconnect', session.token, { method: 'POST', body: {} });
      setCalendars([]);
      setVerifyRes(null);
      await refresh();
      setNotice({ type: 'success', text: 'Google disconnected and scheduling disabled.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function verifySources() {
    setNotice({ type: '', text: '' });
    setBusy(true);
    try {
      const res = await api('/api/subscriber/scheduling/verify-sources', session.token, { method: 'POST', body: {} });
      const json = await res.json();
      setVerifyRes(json.sources || null);
      setNotice({ type: 'success', text: 'Verified connected Google permissions.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function loadCalendars() {
    setNotice({ type: '', text: '' });
    setBusy(true);
    try {
      const res = await api('/api/subscriber/scheduling/calendars', session.token);
      const json = await res.json();
      setCalendars(json.calendars || []);
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function savePolicy() {
    if (!data) return;
    setNotice({ type: '', text: '' });
    try {
      const res = await api('/api/subscriber/scheduling/settings', session.token, {
        method: 'PATCH',
        body: { expected_version: data.version, policy: data.policy },
      });
      const updated = await res.json();
      setData((prev) => ({
        ...prev,
        version: updated.version,
        policy: updated.policy,
        connection: { ...prev.connection, status: updated.status },
      }));
      setNotice({ type: 'success', text: 'Scheduling policy saved.' });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  async function runPreview() {
    setNotice({ type: '', text: '' });
    setPreviewRes(null);
    setBusy(true);
    try {
      const res = await api('/api/subscriber/scheduling/preview', session.token, {
        method: 'POST',
        body: previewReq,
      });
      setPreviewRes(await res.json());
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function actOnRequest(requestId, action, version) {
    setNotice({ type: '', text: '' });
    try {
      const res = await api(`/api/subscriber/scheduling/requests/${requestId}/${action}`, session.token, {
        method: 'POST',
        body: action === 'approve' ? { expected_version: version } : {},
      });
      const json = await res.json();
      await refresh();
      setNotice({
        type: 'success',
        text: action === 'approve' ? `Request status: ${json.status}` : 'Scheduling request declined.',
      });
    } catch (err) {
      if (err.status === 401) expired();
      else setNotice({ type: 'error', text: err.message });
    }
  }

  if (!data) return <p className="empty-copy">Loading scheduling configuration…</p>;

  const { connection, policy } = data;
  const updatePolicy = (patch) => setData((prev) => ({ ...prev, policy: { ...prev.policy, ...patch } }));
  const isConnected = connection.raw_status === 'CONNECTED';

  return (
    <div className="settings-section">
      <div className="two-col">
        <div className="subcard">
          <div className="subcard-head">
            <h3>Google Account &amp; OAuth</h3>
            <span className={`mode-pill ${isConnected ? 'is-ok' : 'is-warn'}`}>{connection.status}</span>
          </div>
          <p className="meta-line">
            Account: <strong>{connection.masked_email || 'Not linked'}</strong>
          </p>
          <p className="meta-line">
            Callback URL: <code>{connection.redirect_uri}</code>
          </p>
          {!connection.oauth_client_configured && (
            <div style={{ marginTop: 6 }}>
              <label className="field-label" htmlFor="oauth-cid">Google OAuth Client ID</label>
              <input id="oauth-cid" className="input" value={clientId} onChange={(e) => setClientId(e.target.value)} placeholder="...apps.googleusercontent.com" />
              <label className="field-label" htmlFor="oauth-csec">Google OAuth Client Secret</label>
              <input id="oauth-csec" type="password" className="input" value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} placeholder="Saved only in encrypted vault" />
              <div className="action-row">
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void saveOAuthClient()}>
                  Save OAuth Credentials
                </button>
              </div>
            </div>
          )}
          <div className="check-group" style={{ marginTop: 6 }}>
            <label className="switch-row">
              <input type="checkbox" checked={scopeOpts.include_write_owned} onChange={(e) => setScopeOpts({ ...scopeOpts, include_write_owned: e.target.checked })} />
              <span>Write owned events</span>
            </label>
            <label className="switch-row">
              <input type="checkbox" checked={scopeOpts.include_tasks} onChange={(e) => setScopeOpts({ ...scopeOpts, include_tasks: e.target.checked })} />
              <span>Tasks (due date)</span>
            </label>
            <label className="switch-row">
              <input type="checkbox" checked={scopeOpts.include_contacts} onChange={(e) => setScopeOpts({ ...scopeOpts, include_contacts: e.target.checked })} />
              <span>Contacts lookup</span>
            </label>
            <label className="switch-row">
              <input type="checkbox" checked={scopeOpts.include_gmail} onChange={(e) => setScopeOpts({ ...scopeOpts, include_gmail: e.target.checked })} />
              <span>Gmail advisory</span>
            </label>
          </div>
          <div className="action-row">
            <button type="button" className="btn btn-primary btn-sm" onClick={() => void openInSystemBrowser()}>
              {isConnected ? 'Reconnect in Chrome' : 'Connect Google (Chrome)'}
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void connectGoogle()}>
              Generate Link
            </button>
            {consentUrl && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => void navigator.clipboard?.writeText(consentUrl).then(
                  () => setNotice({ type: 'info', text: 'Copied launch URL. Paste it into Chrome address bar to connect.' }),
                  () => {}
                )}
              >
                Copy Link
              </button>
            )}
            {isConnected && (
              <>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadCalendars()} disabled={busy}>
                  Load Calendars
                </button>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void verifySources()} disabled={busy}>
                  Verify Permissions
                </button>
                <button type="button" className="btn btn-danger btn-sm" onClick={() => void disconnectGoogle()}>
                  Disconnect
                </button>
              </>
            )}
          </div>
          {verifyRes && (
            <div className="test-badge is-ok" style={{ marginTop: 8 }}>
              {['calendar', 'tasks', 'contacts', 'gmail'].map((k) => {
                const s = verifyRes[k];
                return `${k}: ${s?.ok ? 'OK' : (s?.granted === false ? 'not granted' : (s?.error || 'unavailable'))}`;
              }).join(' · ')}
            </div>
          )}
        </div>

        <div className="subcard">
          <h3>Calendars &amp; Working Hours</h3>
          {calendars.length > 0 && (
            <>
              <label className="field-label" htmlFor="target-cal">Writable target calendar</label>
              <select
                id="target-cal"
                className="input"
                value={policy.target_calendar_id || ''}
                onChange={(e) => {
                  const id = e.target.value;
                  const reqs = new Set(policy.required_calendar_ids || []);
                  if (id) reqs.add(id);
                  updatePolicy({ target_calendar_id: id || null, required_calendar_ids: [...reqs] });
                }}
              >
                <option value="">Select target calendar…</option>
                {calendars.filter((c) => c.writable).map((c) => (
                  <option key={c.id} value={c.id}>{c.summary} ({c.accessRole})</option>
                ))}
              </select>
              <label className="field-label">Conflict calendars checked before booking</label>
              <div className="check-group">
                {calendars.map((c) => {
                  const checked = (policy.required_calendar_ids || []).includes(c.id);
                  return (
                    <label key={c.id} className="switch-row">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) => {
                          const set = new Set(policy.required_calendar_ids || []);
                          if (e.target.checked) set.add(c.id); else set.delete(c.id);
                          updatePolicy({ required_calendar_ids: [...set] });
                        }}
                      />
                      <span>{c.summary}</span>
                    </label>
                  );
                })}
              </div>
            </>
          )}
          <div className="key-row">
            <div style={{ flex: 1 }}>
              <label className="field-label" htmlFor="sched-tz">Timezone (IANA)</label>
              <input id="sched-tz" className="input" value={policy.timezone} onChange={(e) => updatePolicy({ timezone: e.target.value })} />
            </div>
            <div>
              <label className="field-label" htmlFor="sched-start">Start</label>
              <input id="sched-start" className="input" value={policy.working_start} onChange={(e) => updatePolicy({ working_start: e.target.value })} />
            </div>
            <div>
              <label className="field-label" htmlFor="sched-end">End</label>
              <input id="sched-end" className="input" value={policy.working_end} onChange={(e) => updatePolicy({ working_end: e.target.value })} />
            </div>
          </div>
          <div className="check-group" style={{ marginTop: 4 }}>
            {DAYS.map(([iso, label]) => {
              const active = (policy.working_days_iso || []).includes(iso);
              return (
                <label key={iso} className="switch-row">
                  <input
                    type="checkbox"
                    checked={active}
                    onChange={(e) => {
                      const next = e.target.checked
                        ? [...(policy.working_days_iso || []), iso]
                        : (policy.working_days_iso || []).filter((x) => x !== iso);
                      updatePolicy({ working_days_iso: next });
                    }}
                  />
                  <span>{label}</span>
                </label>
              );
            })}
          </div>
          <div className="key-row">
            <div>
              <label className="field-label" htmlFor="sched-dur">Duration (m)</label>
              <input id="sched-dur" type="number" className="input" value={policy.default_duration_minutes} onChange={(e) => updatePolicy({ default_duration_minutes: Number(e.target.value) })} />
            </div>
            <div>
              <label className="field-label" htmlFor="sched-buf">Buffer (m)</label>
              <input id="sched-buf" type="number" className="input" value={policy.buffer_minutes} onChange={(e) => updatePolicy({ buffer_minutes: Number(e.target.value) })} />
            </div>
            <div>
              <label className="field-label" htmlFor="sched-lead">Lead (m)</label>
              <input id="sched-lead" type="number" className="input" value={policy.minimum_notice_minutes} onChange={(e) => updatePolicy({ minimum_notice_minutes: Number(e.target.value) })} />
            </div>
          </div>
        </div>
      </div>

      <div className="two-col">
        <div className="subcard">
          <h3>Authority &amp; Safety Gates</h3>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.scheduling_enabled)} onChange={(e) => updatePolicy({ scheduling_enabled: e.target.checked })} />
            <span>Enable Calendar Scheduling (voice intent routing)</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.live_google_writes_enabled)} onChange={(e) => updatePolicy({ live_google_writes_enabled: e.target.checked })} />
            <span>Enable Live Google Calendar Event Writes</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.automatic_booking_enabled)} onChange={(e) => updatePolicy({ automatic_booking_enabled: e.target.checked })} />
            <span>Allow automatic booking for verified callers</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.availability_disclosure_to_unknown_callers)} onChange={(e) => updatePolicy({ availability_disclosure_to_unknown_callers: e.target.checked })} />
            <span>Offer free alternative times to unknown callers on conflict</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.tasks_enabled)} onChange={(e) => updatePolicy({ tasks_enabled: e.target.checked })} />
            <span>Check Google Tasks (date-only advisory)</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.gmail_enabled)} onChange={(e) => updatePolicy({ gmail_enabled: e.target.checked })} />
            <span>Check Gmail advisory (recent email conflicts)</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.contacts_enabled)} onChange={(e) => updatePolicy({ contacts_enabled: e.target.checked })} />
            <span>Verify caller email via Google Contacts</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.meet_enabled)} onChange={(e) => updatePolicy({ meet_enabled: e.target.checked })} />
            <span>Allow Google Meet links when requested</span>
          </label>
          <label className="switch-row">
            <input type="checkbox" checked={Boolean(policy.invitations_enabled)} onChange={(e) => updatePolicy({ invitations_enabled: e.target.checked })} />
            <span>Send invites only to explicitly spoken emails</span>
          </label>
          <div className="action-row" style={{ marginTop: 8 }}>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => void savePolicy()}>
              Save Scheduling Policy
            </button>
          </div>
        </div>

        <div className="subcard">
          <h3>Read-Only Availability Preview</h3>
          <div className="key-row">
            <input className="input" value={previewReq.date_phrase} onChange={(e) => setPreviewReq({ ...previewReq, date_phrase: e.target.value })} placeholder="tomorrow" aria-label="Preview date" />
            <input className="input" value={previewReq.time_phrase} onChange={(e) => setPreviewReq({ ...previewReq, time_phrase: e.target.value })} placeholder="15:00" aria-label="Preview time" />
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void runPreview()} disabled={busy || !isConnected}>
              Check
            </button>
          </div>
          {previewRes && (
            <div className={`test-badge ${previewRes.available ? 'is-ok' : 'is-bad'}`}>
              {previewRes.status}: {previewRes.detail || `Checked ${(previewRes.checked_sources || []).join(', ')}`}
              {previewRes.alternatives?.length > 0 && ` · Alternatives: ${previewRes.alternatives.map((a) => a.start.slice(11, 16) + 'Z').join(', ')}`}
            </div>
          )}
          <hr className="sep" />
          <h3>Requests &amp; Approvals ({requests.length})</h3>
          {requests.length ? (
            <ul className="admin-inbox-list">
              {requests.map((r) => (
                <li key={r.request_id} className="admin-inbox-item">
                  <div className="inbox-item-top">
                    <strong>{r.payload?.summary || 'Meeting request'}</strong>
                    <span>{r.status}</span>
                  </div>
                  <p className="meta-line">{r.start_utc || 'Unresolved'} ({r.timezone})</p>
                  {r.status.startsWith('PENDING') && (
                    <div className="action-row">
                      <button type="button" className="btn btn-primary btn-sm" onClick={() => void actOnRequest(r.request_id, 'approve', r.version)}>
                        Approve &amp; Book
                      </button>
                      <button type="button" className="btn btn-secondary btn-sm" onClick={() => void actOnRequest(r.request_id, 'decline', r.version)}>
                        Decline
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="empty-copy">No scheduling requests yet.</p>
          )}
        </div>
      </div>
    </div>
  );
}
