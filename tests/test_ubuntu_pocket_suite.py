from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def suite_mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    herdr_dir = tmp_path / "herdr-pocket"
    herdr_dir.mkdir(parents=True, exist_ok=True)
    (herdr_dir / "config.json").write_text(
        json.dumps({"token": "suite_unit_test_secret_token", "pin": "739184"}),
        encoding="utf-8",
    )

    srv_path = REPO_ROOT / "apps/ubuntu-pocket-suite/server.py"
    spec = importlib.util.spec_from_file_location("pocket_suite_test", srv_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    inbox = tmp_path / "UbuntuDrop/Recibidos"
    inbox.mkdir(parents=True, exist_ok=True)
    mod.DROP_INBOX = inbox
    mod.BOX_DIRS["inbox"] = inbox
    mod.PLOTS_DIR = tmp_path / "plots"
    mod.PLOTS_DIR.mkdir(parents=True, exist_ok=True)
    mod.CLIP_HISTORY_FILE = tmp_path / "clip_hist.json"
    return mod


def test_drop_upload_download_and_path_traversal_confinement(suite_mod):
    client = TestClient(suite_mod.app)
    headers = {"X-Pocket-Token": "suite_unit_test_secret_token"}

    # Upload file
    up = client.post(
        "/api/drop/upload",
        headers=headers,
        files=[("files", ("epidemiologia_notas.txt", b"Datos de vigilancia R4", "text/plain"))],
    )
    assert up.status_code == 200
    saved = up.json()["saved"]
    assert len(saved) == 1
    fname = saved[0]["name"]

    # List inbox
    ls_resp = client.get("/api/drop/files?box=inbox", headers=headers)
    assert ls_resp.status_code == 200
    names = [x["name"] for x in ls_resp.json()["items"]]
    assert fname in names

    # Download exact bytes
    dl_resp = client.get(f"/api/drop/download?box=inbox&rel={fname}", headers=headers)
    assert dl_resp.status_code == 200
    assert dl_resp.content == b"Datos de vigilancia R4"

    # Reject directory traversal attempts
    trav_list = client.get("/api/drop/files?box=inbox&subpath=../../..", headers=headers)
    assert trav_list.status_code == 400
    trav_dl = client.get("/api/drop/download?box=inbox&rel=../../../../etc/passwd", headers=headers)
    assert trav_dl.status_code == 404


def test_fhir_r4_structural_validator(suite_mod):
    client = TestClient(suite_mod.app)
    headers = {"X-Pocket-Token": "suite_unit_test_secret_token"}

    valid_obs = {
        "resourceType": "Observation",
        "id": "obs-glucosa-1",
        "status": "final",
        "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0", "display": "Glucose"}]},
        "subject": {"reference": "Patient/pat-01"},
        "valueQuantity": {"value": 94, "unit": "mg/dL"},
    }
    r_ok = client.post("/api/fhir/validate", headers=headers, json={"raw_json": json.dumps(valid_obs)})
    assert r_ok.status_code == 200
    s_ok = r_ok.json()["summary"]
    assert s_ok["valid"] is True
    assert s_ok["resourceType"] == "Observation"
    assert "loinc.org:2339-0" in s_ok["entries"][0]["codes"]

    # Missing mandatory status, code, and subject on Observation
    bad_obs = {"resourceType": "Observation", "id": "incomplete"}
    r_bad = client.post("/api/fhir/validate", headers=headers, json={"raw_json": json.dumps(bad_obs)})
    s_bad = r_bad.json()["summary"]
    assert s_bad["valid"] is False
    assert len(s_bad["issues"]) >= 2

    # Syntax error in JSON
    r_syn = client.post("/api/fhir/validate", headers=headers, json={"raw_json": "{invalid_json:"})
    assert r_syn.json()["summary"]["valid"] is False


def test_deck_protected_pids(suite_mod):
    client = TestClient(suite_mod.app)
    headers = {"X-Pocket-Token": "suite_unit_test_secret_token"}

    for protected_pid in (1, os.getpid()):
        r = client.post("/api/deck/action", headers=headers, json={"action": "kill_pid", "pid": protected_pid})
        assert r.status_code == 400
