# Optional private Asterisk and Linphone lab

Use a dedicated Linux host with Docker Compose v2 and a package-managed Asterisk with PJSIP. Run the web stack in a browser on the same host. The phone needs access to the host on a private Wi-Fi or secured test network. Docker host networking lets the LiveKit and SIP bridge legs use loopback. The Asterisk package owns the private LAN listener for the handsets.

Reserve a private IPv4 address for the host and each phone. Restrict inbound UDP 5060 and 12000–12100 on the host firewall to the two phone IP addresses. Block inbound LAN access to Redis 6389, LiveKit 7880�7882 and the SIP bridge on UDP 5062 and 13000�13100. Keep those services on loopback. Use a dedicated testing network with client communication enabled and no public port forwarding. SIP signaling and RTP on the handset leg use UDP in this setup.

## Start the lab

1. In the project’s `.env`, set `LIVEKIT_URL=ws://127.0.0.1:7880` and `VOICE_SIP_LAB=1`. Set unique local LiveKit credentials, with a secret at least 32 characters long, and set the Gemini and Groq keys. Fill in the `LAB_*` variables. Use separate random passwords at least 20 characters long for both phones.
2. From the project directory, install `requirements.txt` and `requirements-voice.txt` into the Python 3.12 virtual environment. Then run:

   ```sh
   docker compose --env-file .env -f sip-lab/compose.yaml config --quiet
   docker compose --env-file .env -f sip-lab/compose.yaml up -d
   python sip_lab.py provision
   python sip_lab.py prepare-asterisk
   ```

3. On the dedicated PBX, back up `/etc/asterisk/pjsip.conf`, `extensions.conf` and `rtp.conf`. Install the generated files from `data/sip-lab/` with read access for the Asterisk service account, then restart Asterisk so the transport bindings take effect. Inspect registration with `sudo asterisk -rx 'pjsip show contacts'` and the dial plan with `sudo asterisk -rx 'dialplan show private-handsets'`.
4. Run `python start_voice.py --rehearsal` in the environment. The launcher uses the lab’s existing LiveKit service. Use the Live call and Subscriber inbox pages on the host. SIP calls route to fictional subscriber 001.

## Linphone Android

1. Install Linphone and connect the phone to the private lab Wi-Fi. Allow microphone access. Choose **Third-Party SIP Account** on the home or account setup screen and continue past the information page.
2. On the caller’s phone enter username and authentication ID `6003`, the value of `LAB_PASSWORD_6003`, and the PBX’s `LAB_PBX_IPV4` as the SIP domain/server. Choose **UDP** transport. Use port **5060**, writing the domain as `<PBX-IP>:5060` if the app has a combined server field. Leave outbound proxy empty unless the app requires a server URI, in which case use `sip:<PBX-IP>:5060;transport=udp`. On the subscriber phone repeat with `6002` and `LAB_PASSWORD_6002`. Verify the apps report registration.
3. From 6003 dial `6002` and answer on the subscriber phone. Check that the parties can hear each other. Dial again and let it ring for 15 seconds, listening for the AI assistant. Dial `6001` to reach the assistant directly. If abbreviated dialing is unavailable, use `sip:6001@<PBX-IP>` for the assistant or `sip:6002@<PBX-IP>` for the subscriber. Keep Linphone open during the rehearsal so Android background restrictions do not suppress the ring.
4. Give verbal consent, speak a fictional message, correct a detail, confirm, and hang up. Verify the message appears once in subscriber 001’s inbox. A call answered by 6002 stays in Asterisk and produces no AI message.

The route accepts only the local Asterisk bridge at 127.0.0.1 into LiveKit SIP on 6001. The Compose services expose no public SIP or carrier route. Configuration and wiring are included for an optional rehearsal. Android registration, diversion and audio still require testing with the Linux host and handsets.

[LiveKit SIP reference Compose](https://github.com/livekit/sip/blob/main/docker-compose.yaml) · [LiveKit dispatch rules](https://docs.livekit.io/telephony/accepting-calls/dispatch-rule/) · [Asterisk PJSIP examples](https://docs.asterisk.org/Configuration/Channel-Drivers/SIP/Configuring-res_pjsip/res_pjsip-Configuration-Examples/) · [Linphone mobile account instructions](https://www.linphone.org/en/docs/login-sip-account/)
