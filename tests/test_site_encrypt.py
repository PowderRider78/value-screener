"""The published site must be ciphertext only; the right password decrypts it, a wrong one cannot."""
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from screener import vault
from screener.site import build_site, verify_protected

WEB = Path(__file__).resolve().parent.parent / "screener" / "web"
PW = "test-password-not-the-real-one"


def fake_output(tmp):
    out = Path(tmp) / "output"; (out / "icons").mkdir(parents=True)
    for n in ["index.html", "sw.js", "manifest.webmanifest"]:
        (out / n).write_bytes((WEB / n).read_bytes())
    (out / "icons" / "icon-192.png").write_bytes(b"\x89PNG fake")
    (out / "rankings.json").write_text(json.dumps({"sectors": {"Technology": [{"ticker": "SNDK", "composite": 80.1}]}}))
    (out / "volume.json").write_text(json.dumps({"sectors": {"Technology": {"dollar_volume": 1}}}))
    (out / "rankings_all.csv").write_text("ticker,composite\nSNDK,80.1\n")
    (out / "dashboard.html").write_text("<html>SNDK composite</html>")
    return out


def test_only_ciphertext_published_and_roundtrip():
    with tempfile.TemporaryDirectory() as tmp:
        dest = build_site(fake_output(tmp), Path(tmp) / "site", password=PW)
        names = sorted(p.name for p in dest.iterdir())
        assert names == [".nojekyll", "app.enc", "icons", "index.html", "manifest.webmanifest", "rankings.enc", "sw.js", "volume.enc"], names
        for p in dest.rglob("*"):
            if p.is_file() and p.suffix != ".png":
                b = p.read_bytes()
                assert b"SNDK" not in b and b"composite" not in b and b"ticker" not in b, p.name
        key = vault.derive_key(PW)
        assert json.loads(vault.decrypt(key, (dest / "rankings.enc").read_bytes()))["sectors"]["Technology"][0]["ticker"] == "SNDK"
        app = vault.decrypt(key, (dest / "app.enc").read_bytes()).decode()
        assert "ENCRYPTED = true" in app and "STATIC_SITE = true" in app
        login = (dest / "index.html").read_text()
        assert vault.SALT_HEX in login and str(vault.ITERATIONS) in login and "/*__" not in login


def test_wrong_password_fails():
    with tempfile.TemporaryDirectory() as tmp:
        dest = build_site(fake_output(tmp), Path(tmp) / "site", password=PW)
        try:
            vault.decrypt(vault.derive_key("wrong"), (dest / "rankings.enc").read_bytes()); assert False
        except Exception as e:
            assert type(e).__name__ == "InvalidTag"


def test_fresh_iv_each_build():
    with tempfile.TemporaryDirectory() as tmp:
        out = fake_output(tmp)
        a = (build_site(out, Path(tmp) / "s1", password=PW) / "rankings.enc").read_bytes()
        b = (build_site(out, Path(tmp) / "s2", password=PW) / "rankings.enc").read_bytes()
        assert a != b and a[:12] != b[:12]


def test_no_password_refuses_to_build(monkeypatch=None):
    import os
    old = os.environ.pop(vault.ENV_VAR, None); real = vault.PASSWORD_FILE
    vault.PASSWORD_FILE = Path("/nonexistent/dashboard_password")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                build_site(fake_output(tmp), Path(tmp) / "site"); assert False, "must not build without a password"
            except SystemExit as e:
                assert "no dashboard password" in str(e)
    finally:
        vault.PASSWORD_FILE = real
        if old is not None: os.environ[vault.ENV_VAR] = old


def test_guard_catches_leaks():
    with tempfile.TemporaryDirectory() as tmp:
        dest = build_site(fake_output(tmp), Path(tmp) / "site", password=PW)
        (dest / "rankings.json").write_text("{}")
        try:
            verify_protected(dest); assert False
        except SystemExit as e:
            assert "unexpected files" in str(e)
        (dest / "rankings.json").unlink(); (dest / "sw.js").write_text("// SNDK")
        try:
            verify_protected(dest); assert False
        except SystemExit as e:
            assert "plaintext marker" in str(e)


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
    print("ALL PASS")


def test_sim_published_only_encrypted():
    with tempfile.TemporaryDirectory() as tmp:
        out = fake_output(tmp)
        (out / "sim.json").write_text(json.dumps({"start": "2026-12-07T09:30:00-05:00", "holdings": [{"ticker": "SNDK"}],
                                                  "tax": {"open_lots": []}, "rules_text": ["x"]}))
        dest = build_site(out, Path(tmp) / "site", password=PW)
        assert (dest / "sim.enc").exists() and not (dest / "sim.json").exists()
        b = (dest / "sim.enc").read_bytes()
        assert b"holdings" not in b and b"SNDK" not in b and b"open_lots" not in b
        assert json.loads(vault.decrypt(vault.derive_key(PW), b))["holdings"][0]["ticker"] == "SNDK"
        sw = (dest / "sw.js").read_text()
        assert "vs-shell-v15" in sw and "./sim.enc" in sw
