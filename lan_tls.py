"""Automatic LAN IP detection and local Root CA / TLS certificate generation for same-network mobile access."""
from datetime import UTC, datetime, timedelta
import ipaddress
from pathlib import Path
import socket
import subprocess
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from voice_config import ROOT

CERT_DIR = ROOT / "data" / "certs"


def detect_lan_ip() -> str | None:
    """Detect the active non-loopback LAN IPv4 address of this host."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith(("127.", "169.254.")):
                return ip
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "169.254.")):
                return ip
    except OSError:
        pass
    return None


def _cert_has_ip(cert_path: Path, ip: str) -> bool:
    if not cert_path.is_file():
        return False
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        if cert.not_valid_after_utc <= datetime.now(UTC) + timedelta(days=1):
            return False
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        ips = {str(addr) for addr in san.get_values_for_type(x509.IPAddress)}
        return ip in ips and "127.0.0.1" in ips
    except Exception:
        return False


def ensure_lan_certificates(lan_ip: str, cert_dir: Path | None = None) -> tuple[Path, Path, Path]:
    """Ensure a local Root CA and a LAN SAN TLS certificate exist and are locally trusted."""
    target = Path(cert_dir or CERT_DIR)
    target.mkdir(parents=True, exist_ok=True)
    ca_cert_path = target / "ca.crt"
    ca_key_path = target / "ca.key"
    srv_cert_path = target / "server.crt"
    srv_key_path = target / "server.key"

    now = datetime.now(UTC)

    # Load or generate local Root CA
    if ca_cert_path.is_file() and ca_key_path.is_file():
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_subject = x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MTN Ghana Demo Local CA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "MTN Personal Call Assistant Demo CA"),
        ])
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_subject)
            .issuer_name(ca_subject)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=1825))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True, content_commitment=False, key_encipherment=False,
                    data_encipherment=False, key_agreement=False, key_cert_sign=True,
                    crl_sign=True, encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
        ca_key_path.write_bytes(
            ca_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )

    # Generate or refresh LAN server certificate if missing or IP changed
    if not (_cert_has_ip(srv_cert_path, lan_ip) and srv_key_path.is_file()):
        srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        srv_subject = x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MTN Ghana Demo"),
            x509.NameAttribute(NameOID.COMMON_NAME, lan_ip),
        ])
        san = x509.SubjectAlternativeName([
            x509.IPAddress(ipaddress.ip_address(lan_ip)),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            x509.DNSName("localhost"),
        ])
        srv_cert = (
            x509.CertificateBuilder()
            .subject_name(srv_subject)
            .issuer_name(ca_cert.subject)
            .public_key(srv_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(san, critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
            )
            .sign(ca_key, hashes.SHA256())
        )
        srv_cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
        srv_key_path.write_bytes(
            srv_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )

    if sys.platform == "win32":
        _ensure_windows_user_trust(ca_cert_path, ca_cert)

    return ca_cert_path, srv_cert_path, srv_key_path


def is_ca_trusted(ca_cert_path: Path | None = None) -> bool:
    """Return True if the local Demo Root CA is already installed in Windows CurrentUser Root store."""
    if sys.platform != "win32":
        return True
    cert_path = ca_cert_path or (CERT_DIR / "ca.crt")
    if not cert_path.is_file():
        return False
    try:
        ca_cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        thumb = ca_cert.fingerprint(hashes.SHA1()).hex().upper()
        check = subprocess.run(
            ["certutil", "-user", "-verifystore", "Root", thumb],
            capture_output=True, text=True, timeout=4,
        )
        return check.returncode == 0
    except Exception:
        return False


def _ensure_windows_user_trust(ca_cert_path: Path, ca_cert: x509.Certificate) -> None:
    """Install the local Root CA silently when elevated; avoid blocking GUI prompts otherwise."""
    try:
        import ctypes
        if is_ca_trusted(ca_cert_path):
            return
        if not bool(ctypes.windll.shell32.IsUserAnAdmin()):
            return
        subprocess.run(
            ["certutil", "-addstore", "-f", "Root", str(ca_cert_path)],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        pass
