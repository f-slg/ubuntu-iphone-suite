from __future__ import annotations

import importlib.util
import json
import plistlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def herdr_mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    # Provide dummy icon files in isolated HOME for mobileconfig assembly
    for sub in ("vscode-mobile", "ios-gps-map"):
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        (d / "icon-180.png").write_bytes((REPO_ROOT / "assets/icons/herdr-pocket-180.png").read_bytes())
    ups_ic = tmp_path / "ubuntu-pocket-suite/icons"
    ups_ic.mkdir(parents=True, exist_ok=True)
    for name in ("drop-180.png", "r-180.png", "deck-180.png", "fhir-180.png"):
        (ups_ic / name).write_bytes((REPO_ROOT / "assets/icons" / name).read_bytes())

    srv_path = REPO_ROOT / "apps/herdr-pocket/server.py"
    spec = importlib.util.spec_from_file_location("herdr_server_test", srv_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod.CONFIG_FILE = tmp_path / "config.json"
    mod.CONFIG.update(
        {
            "token": "test_master_secret_token_256bit_value",
            "pin": "482910",
            "ntfy_topic": "herdr-unit-test-topic",
            "ntfy_server": "https://ntfy.sh",
        }
    )
    # Clean any accidental config.json written in apps/herdr-pocket during import
    accidental = REPO_ROOT / "apps/herdr-pocket/config.json"
    if accidental.exists():
        accidental.unlink()
    return mod


def test_hmac_quick_action_signatures(herdr_mod):
    now = int(time.time())
    exp = now + 3600
    sig = herdr_mod.sign_quick_action("continue", "t17g", exp)

    assert herdr_mod.verify_quick_action("continue", "t17g", exp, sig, now_ts=now) is True
    # Reject action tampering
    assert herdr_mod.verify_quick_action("enter", "t17g", exp, sig, now_ts=now) is False
    # Reject terminal address tampering
    assert herdr_mod.verify_quick_action("continue", "t99z", exp, sig, now_ts=now) is False
    # Reject expired signature
    assert herdr_mod.verify_quick_action("continue", "t17g", exp, sig, now_ts=exp + 1) is False


def test_ntfy_payload_utf8_and_zero_master_token_leak(herdr_mod):
    term = {
        "address": "t17g",
        "where": "Epidemiología · Capítulo 4",
        "agent": "claude",
        "status": "blocked",
    }
    snippet = "¿Deseas aplicar los cambios en análisis espacial (Sí/No)?"
    payload = herdr_mod.build_ntfy_payload(term, snippet=snippet, base_origin="http://100.64.0.10:8788")

    assert payload is not None
    serialized = json.dumps(payload, ensure_ascii=False)
    # Master token MUST NOT appear anywhere in the push relay payload
    assert herdr_mod.CONFIG["token"] not in serialized
    assert herdr_mod.CONFIG["pin"] not in serialized
    assert "Epidemiología" in payload["title"]
    assert "análisis espacial" in payload["message"]
    assert len(payload["actions"]) == 3
    labels = [a["label"] for a in payload["actions"]]
    assert labels == ["Continua", "Aprobar (Enter)", "Ver consola"]


def test_quick_action_http_endpoints(herdr_mod):
    client = TestClient(herdr_mod.app, raise_server_exceptions=False)
    exp = int(time.time()) + 600
    valid_sig = herdr_mod.sign_quick_action("continue", "test", exp)

    # Tampered signature -> 403
    r_bad = client.get(f"/api/quick-action/continue?addr=test&exp={exp}&sig=0000bad")
    assert r_bad.status_code == 403

    # Valid signature GET -> 200 confirmation card + cookie
    r_ok = client.get(f"/api/quick-action/continue?addr=test&exp={exp}&sig={valid_sig}")
    assert r_ok.status_code == 200
    assert "Acción ejecutada" in r_ok.text
    assert "herdr_token" in r_ok.cookies

    # Valid signature POST -> 200 JSON
    r_post = client.post(f"/api/quick-action/continue?addr=test&exp={exp}&sig={valid_sig}")
    assert r_post.status_code == 200
    assert r_post.json()["ok"] is True


def test_mobileconfig_seven_webclips_and_tailscale_https(herdr_mod, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(herdr_mod.app)
    tok = herdr_mod.CONFIG["token"]

    # 1. Standard LAN/Tailscale IP provisioning
    r = client.get(f"/instalar-apps.mobileconfig?token={tok}", headers={"Host": "100.64.12.34:8788"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-apple-aspen-config")
    pl = plistlib.loads(r.content)
    clips = pl["PayloadContent"]
    assert len(clips) == 7
    for clip in clips:
        assert clip["PayloadType"] == "com.apple.webClip.managed"
        assert clip["FullScreen"] is True
        assert clip["Precomposed"] is True
        assert len(clip["Icon"]) > 2000
        assert "100.64.12.34" in clip["URL"]

    # 2. Tailscale Serve HTTPS (.ts.net) provisioning
    monkeypatch.setattr(
        herdr_mod,
        "detect_tailscale_https",
        lambda: {
            "domain": "workstation.tailnet.ts.net",
            "herdr_port": 8443,
            "vscode_port": 8444,
            "suite_port": 8445,
            "gps_port": 8446,
        },
    )
    r_tls = client.get(
        f"/instalar-apps.mobileconfig?token={tok}&https=1",
        headers={"Host": "workstation.tailnet.ts.net:8443"},
    )
    assert r_tls.status_code == 200
    pl_tls = plistlib.loads(r_tls.content)
    for clip in pl_tls["PayloadContent"]:
        assert clip["URL"].startswith("https://workstation.tailnet.ts.net:")
