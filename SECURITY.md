# Security and privacy

## Showcase deployment boundary

Run Streamlit and both gateways on a trusted workstation. The original voice gateway and unauthenticated loopback Streamlit must stay off the mobile network. Expose only the approved FastAPI mobile routes behind trusted HTTPS on an authorised LAN or VPN. The mobile gateway matches the exact allowed origin and requires an HTTPS request for the configured remote hostname. Trust forwarding headers only from the loopback proxy. Install the proxy certificate on authorised handsets or use your existing trusted TLS setup. Example routes are included in [the proxy template](Caddyfile.showcase.example).

QR links carry cryptographically random five-minute, single-use invitations in URL fragments. The browser removes the fragment and keeps the 25-minute session token in tab storage. SQLite stores token digests. Caller grants can obtain one microphone-only room. Subscriber grants are bound to one fictional inbox. Operator grants can be redeemed and used only on the local origin. Mutations require an exact same-origin request. FastAPI streams only the authorized view and checks expiry while the stream is open.

PSTN and carrier SMS infrastructure are outside this demo. Local workstation access is trusted. Use isolated rehearsal storage and fictional data. The fictional browser demonstration discloses transcription before collecting a message and records permission as not requested. Permission-required calls send voice for permission recognition and withhold caller transcript and structured data until an affirmative reply. Caller projections are scoped by subscriber and expire after 20 minutes. The demo stores confirmed transcript text and derived audio levels. LiveKit raw audio recording is disabled. Avoid logging bearer URLs, grants, request bodies or vendor credentials. Retain only the credentials and records needed for the authorised demonstration.


Use fictional callers and subscribers. The private demo does not implement authenticated subscriber or operator roles. A production deployment needs tenant-scoped authentication, access controls and independent audit review.

- Keep keys in Streamlit secrets or process environment variables. The packaged examples contain blank key fields. No caller data goes to either provider until the caller agrees to processing by Gemini or Groq. A fallback provider may receive call context and a new input after failure. If Gemini already returned a complete transcription, the app can reuse text without resending the recording.
- Caller input and provider output are untrusted. Provider requests have no app tools for telephony, messaging or persistence. The backend validates audio bounds, typed input and model JSON. Safety refusals, invalid user input and unknown internal errors stop automatic routing for that request.
- Transition events contain fixed categories, provider names, timestamps and simulation flags. Raw API errors, call content and credentials stay out of those events and the operator export. Only a caller-confirmed draft becomes an inbox record.
- Audio stays transient in the application. Provider-side retention varies by provider and tier. Local SQLite is an access-controlled, single-user option and stores records on disk. Message deletion removes stored transcripts, and demo retention is applied on relevant pages.

## Ghana production review

Review the lawful basis, caller disclosures, consent, controller registration, purpose limits, retention, rights, security and processing contracts under Ghana’s Data Protection Act, 2012 (Act 843). Assess overseas processing and data-use terms before using genuine caller data. [Ghana Data Protection Act](https://nca.org.gh/wp-content/uploads/2020/09/Data-Protection-Act-2012.pdf) · [Google API terms](https://aistudio.google.com/docs/terms) · [Groq DPA](https://console.groq.com/docs/legal/customer-data-processing-addendum)

Confirm service classification, operator approval and applicable registration with MTN and the National Communications Authority before public carrier or SMS integration. [NCA value-added services guidance](https://nca.org.gh/value-added-services-vas/)
