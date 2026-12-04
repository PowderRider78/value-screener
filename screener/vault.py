"""Password protection for the published (GitHub Pages) site.

Everything published is ciphertext except a tiny login page: the app HTML and every data file are encrypted with
AES-256-GCM under a key derived from the dashboard password with PBKDF2-HMAC-SHA256 (600k iterations). The browser
decrypts with WebCrypto after the password is entered. The password never leaves this machine / the Actions secret.

File format: 12-byte random IV || ciphertext || 16-byte GCM tag (what WebCrypto's AES-GCM expects).
"""
import os
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import hashlib
from .config import STATE_DIR

ITERATIONS = 600_000
# Public, fixed salt: the key must stay stable across builds so a "remembered" key keeps working. A salt is not secret.
SALT_HEX = "6b6c696e6b2d73616c742d76310a9f3c"
PASSWORD_FILE = STATE_DIR / "dashboard_password"
ENV_VAR = "DASHBOARD_PASSWORD"


def load_password():
    """Password from $DASHBOARD_PASSWORD (Actions secret) or state/dashboard_password. Never logged."""
    pw = os.environ.get(ENV_VAR)
    if not pw and PASSWORD_FILE.exists():
        pw = PASSWORD_FILE.read_text()
    pw = (pw or "").rstrip("\r\n")
    if not pw:
        raise SystemExit(f"no dashboard password: set ${ENV_VAR} or create {PASSWORD_FILE} (refusing to publish unprotected data)")
    return pw


def derive_key(password):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(SALT_HEX), ITERATIONS, 32)


def encrypt(key, data):
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, data, None)


def decrypt(key, blob):
    return AESGCM(key).decrypt(blob[:12], blob[12:], None)
