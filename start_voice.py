"""Build the local call UI and supervise the worker, token gateway and Streamlit."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from time import sleep

from voice_config import ROOT, load_settings, web_settings


def set_showcase_availability():
    """Use credentialed service checks to label startup availability honestly."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from showcase_preflight import check_gemini, check_groq

    def primary():
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if key:
            asyncio.run(check_gemini(key))
        return bool(key)

    def backup():
        key = os.getenv("GROQ_API_KEY")
        return bool(key and check_groq(key, speech=False))

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {name: pool.submit(check) for name, check in (("PRIMARY", primary), ("BACKUP", backup))}
        for name, job in jobs.items():
            try:
                available = job.result()
            except Exception:
                available = False
            os.environ[f"SHOWCASE_{name}_AVAILABILITY"] = "available" if available else "unavailable"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--showcase", action="store_true", help="Start the Command Centre and mobile gateway")
    parser.add_argument("--rehearsal", action="store_true", help="Expose the voice failover rehearsal trigger")
    parser.add_argument("--local-livekit", type=Path, help="Run a downloaded LiveKit server on loopback")
    parser.add_argument("--reuse-web-build", action="store_true", help="Reuse a previously compiled browser client")
    args = parser.parse_args()
    load_settings()
    os.environ.update(VOICE_MODE="1", VOICE_REHEARSAL="1" if args.rehearsal else "0")
    os.environ.setdefault("VOICE_TICKET_SECRET", secrets.token_urlsafe(48))
    os.environ.setdefault("VOICE_APP_ORIGIN", "http://127.0.0.1:8501")
    if args.local_livekit:
        os.environ.update(LIVEKIT_URL="ws://127.0.0.1:7880", LIVEKIT_API_KEY="devkey", LIVEKIT_API_SECRET="secret")
    lan_ip = None
    if args.showcase:
        if os.getenv("SHOWCASE_DISABLE_LAN") != "1" and not os.getenv("SHOWCASE_PUBLIC_ORIGIN"):
            from lan_tls import detect_lan_ip, ensure_lan_certificates
            lan_ip = detect_lan_ip()
            if lan_ip:
                _, srv_cert, srv_key = ensure_lan_certificates(lan_ip)
                os.environ["SHOWCASE_PUBLIC_ORIGIN"] = f"https://{lan_ip}:8771"
                os.environ.setdefault("VOICE_BROWSER_LIVEKIT_URL", f"wss://{lan_ip}:8771")
                os.environ["SHOWCASE_LAN_HTTPS_PORT"] = "8771"
                os.environ["SHOWCASE_TLS_CERT"] = str(srv_cert)
                os.environ["SHOWCASE_TLS_KEY"] = str(srv_key)
                print(f"Same-network mobile access ready: https://{lan_ip}:8771 (CA: http://{lan_ip}:8772/ca.crt)", flush=True)
        from showcase_config import validate_origins
        try:
            validate_origins()
        except ValueError as exc:
            parser.error(str(exc))
        os.environ["SHOWCASE_MODE"] = "1"
        set_showcase_availability()
    if not all(os.getenv(name) for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")):
        parser.error("Configure LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET in .env or use --local-livekit.")
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
        print("Gemini credentials are missing.", flush=True)
    if not os.getenv("GROQ_API_KEY"):
        print("Groq credentials are missing.", flush=True)

    from urllib.parse import urlsplit

    origin = urlsplit(web_settings()[1])
    if origin.hostname != "127.0.0.1" or origin.scheme != "http" or not origin.port:
        parser.error("VOICE_APP_ORIGIN must be http://127.0.0.1:<port> for this launcher.")
    web = ROOT / "voice-web"
    if args.reuse_web_build:
        required = ["index.html", "showcase.html"] if args.showcase else ["index.html"]
        if not all((web / "dist" / page).is_file() for page in required):
            parser.error("A compiled browser client is required to reuse the build.")
    else:
        npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm")
        if npm is None:
            parser.error("Install Node.js and npm to build the embedded call interface.")
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=web, check=True)
        subprocess.run([npm, "run", "build"], cwd=web, check=True)

    children = []
    try:
        if args.local_livekit:
            bind_ip = "0.0.0.0" if lan_ip else "127.0.0.1"
            node_ip = lan_ip or "127.0.0.1"
            children.append(subprocess.Popen([
                str(args.local_livekit.resolve()), "--dev", "--bind", bind_ip, "--node-ip", node_ip,
            ], cwd=ROOT))
        commands = [["voice_agent.py", "start"], ["voice_gateway.py"], [
            "-m", "streamlit", "run", "app.py", "--server.address", "127.0.0.1",
            "--server.port", str(origin.port), "--browser.gatherUsageStats", "false",
        ]]
        if args.showcase:
            commands.append(["showcase_api.py"])
        for command in commands:
            children.append(subprocess.Popen([sys.executable, *command], cwd=ROOT))
        page = "Presentation Command Centre" if args.showcase else "Live call"
        print(f"Open {web_settings()[1]} and choose {page}.", flush=True)
        while all(child.poll() is None for child in children):
            sleep(0.3)
        return next((code for child in children if (code := child.poll())), 1)
    except KeyboardInterrupt:
        return 0
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
