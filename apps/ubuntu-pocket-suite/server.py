#!/usr/bin/env python3
"""
Ubuntu Pocket Suite (Port 8796)
Serves 4 standalone fullscreen iPhone PWAs connected to Ubuntu (zero repo pollution):
  1. /drop -> Ubuntu Drop (AirDrop-like iPhone <-> Ubuntu file & clipboard bridge)
  2. /r    -> R Pocket Lab (R console + Retina HD ggplot2/geoecu/pobecu plot studio)
  3. /deck -> Ubuntu Deck (Live system telemetry monitor + Stream Deck controls)
  4. /fhir -> FHIR Pocket (HL7 FHIR R4 client, local sample explorer & validator)
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Literal, Optional

import psutil
import requests
import uvicorn
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("ubuntu-pocket-suite")

BASE_DIR = Path(__file__).resolve().parent
ICONS_DIR = BASE_DIR / "icons"
PLOTS_DIR = BASE_DIR / "plots"
PLOTS_DIR.mkdir(parents=True, exist_ok=True)

DROP_INBOX = (Path.home() / "UbuntuDrop/Recibidos")
DROP_INBOX.mkdir(parents=True, exist_ok=True)
CLIP_HISTORY_FILE = BASE_DIR / "clipboard_history.json"

HERDR_CONFIG_FILE = (Path.home() / "herdr-pocket/config.json")
PORT = int(os.environ.get("POCKET_SUITE_PORT", "8796"))


def get_auth_creds() -> tuple[str, str]:
    if HERDR_CONFIG_FILE.exists():
        try:
            d = json.loads(HERDR_CONFIG_FILE.read_text(encoding="utf-8"))
            return str(d.get("token", "")), str(d.get("pin", "000000"))
        except Exception:
            pass
    return "pocket_default_token", "000000"


def check_token_or_pin(val: Optional[str]) -> bool:
    if not val:
        return False
    tok, pin = get_auth_creds()
    v = val.strip()
    return (bool(tok) and hmac.compare_digest(v, tok)) or (bool(pin) and hmac.compare_digest(v, pin))


def is_local(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost")


async def require_auth(
    request: Request,
    x_pocket_token: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
) -> None:
    cookie_tok = request.cookies.get("herdr_token") or request.cookies.get("pocket_token")
    if is_local(request) or check_token_or_pin(x_pocket_token) or check_token_or_pin(token) or check_token_or_pin(cookie_tok):
        return
    raise HTTPException(status_code=401, detail="PIN o sesión requerida")


app = FastAPI(title="Ubuntu Pocket Suite", version="1.0.0")


class LoginPayload(BaseModel):
    pin_or_token: str


class ClipboardPayload(BaseModel):
    text: str


class RRunPayload(BaseModel):
    code: str
    dark_plot: bool = False


class DeckActionPayload(BaseModel):
    action: str
    pid: Optional[int] = None
    message: Optional[str] = None


class FhirQueryPayload(BaseModel):
    base_url: str = "https://hapi.fhir.org/baseR4"
    path: str = "Patient?_count=10"


class FhirValidatePayload(BaseModel):
    raw_json: str


# --- Shared Auth & App Pages ---
@app.post("/api/auth/login")
async def api_login(payload: LoginPayload, response: Response) -> dict[str, Any]:
    if not check_token_or_pin(payload.pin_or_token):
        await asyncio.sleep(0.3)
        raise HTTPException(status_code=401, detail="PIN incorrecto")
    tok, _ = get_auth_creds()
    response.set_cookie("pocket_token", tok, max_age=86400 * 90, httponly=False, samesite="lax")
    return {"ok": True, "token": tok}


def _serve_html(filename: str) -> FileResponse:
    return FileResponse(
        BASE_DIR / filename,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/")
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/deck")


@app.get("/drop")
async def page_drop() -> FileResponse:
    return _serve_html("drop.html")


@app.get("/r")
async def page_r() -> FileResponse:
    return _serve_html("r.html")


@app.get("/deck")
async def page_deck() -> FileResponse:
    return _serve_html("deck.html")


@app.get("/fhir")
async def page_fhir() -> FileResponse:
    return _serve_html("fhir.html")


APP_META = {
    "drop": ("Ubuntu Drop", "UbuntuDrop", "/drop", "#0f173e"),
    "r": ("R Pocket Lab", "RPocket", "/r", "#0a1c38"),
    "deck": ("Ubuntu Deck", "UbuntuDeck", "/deck", "#2e1038"),
    "fhir": ("FHIR Pocket", "FHIRPocket", "/fhir", "#450a1a"),
}


@app.get("/manifest/{app_id}.json")
async def app_manifest(app_id: str) -> JSONResponse:
    if app_id not in APP_META:
        raise HTTPException(status_code=404)
    name, short, start_url, theme = APP_META[app_id]
    return JSONResponse(
        {
            "name": name,
            "short_name": short,
            "start_url": start_url,
            "display": "standalone",
            "background_color": "#090d16",
            "theme_color": theme,
            "icons": [
                {"src": f"/icons/{app_id}-180.png?v=2", "sizes": "180x180", "type": "image/png"},
                {"src": f"/icons/{app_id}-512.png?v=2", "sizes": "512x512", "type": "image/png"},
            ],
        }
    )


@app.get("/icons/{filename}")
async def serve_icon(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    target = (ICONS_DIR / safe_name).resolve()
    if not str(target).startswith(str(ICONS_DIR)) or not target.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(target, media_type="image/png", headers={"Cache-Control": "no-cache"})


def _desktop_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
    return env


def _notify_ubuntu(title: str, body: str) -> None:
    ns = shutil.which("notify-send")
    if ns:
        try:
            subprocess.Popen([ns, title, body], env=_desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


# =====================================================================
# 1. UBUNTU DROP (iPhone <-> Ubuntu File & Clipboard Bridge)
# =====================================================================
BOX_DIRS: dict[str, Path] = {
    "inbox": DROP_INBOX,
    "downloads": (Path.home() / "Descargas") if (Path.home() / "Descargas").exists() else (Path.home() / "Downloads"),
    "docs": (Path.home() / "Documentos"),
    "pics": (Path.home() / "Imágenes") if (Path.home() / "Imágenes").exists() else (Path.home() / "Pictures"),
}


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w.\-() áéíóúÁÉÍÓÚñÑ]", "_", Path(name).name).strip()
    return cleaned or f"archivo_{int(time.time())}"


@app.post("/api/drop/upload", dependencies=[Depends(require_auth)])
async def api_drop_upload(files: list[UploadFile] = File(...)) -> dict[str, Any]:
    DROP_INBOX.mkdir(parents=True, exist_ok=True)
    saved: list[dict[str, Any]] = []
    for up in files:
        fname = _safe_filename(up.filename or "iphone_upload")
        dest = DROP_INBOX / fname
        if dest.exists():
            dest = DROP_INBOX / f"{dest.stem}_{int(time.time())}{dest.suffix}"
        size = 0
        with dest.open("wb") as out_f:
            while True:
                chunk = await up.read(1024 * 512)
                if not chunk:
                    break
                out_f.write(chunk)
                size += len(chunk)
        saved.append({"name": dest.name, "size": size})
    if saved:
        names_preview = ", ".join(x["name"] for x in saved[:3])
        _notify_ubuntu("⚡ Ubuntu Drop", f"Recibido desde tu iPhone: {names_preview}")
    return {"ok": True, "saved": saved, "inbox_dir": str(DROP_INBOX)}


@app.get("/api/drop/files", dependencies=[Depends(require_auth)])
async def api_drop_files(
    box: Literal["inbox", "downloads", "docs", "pics"] = Query(default="inbox"),
    subpath: str = Query(default=""),
) -> dict[str, Any]:
    root = BOX_DIRS.get(box, DROP_INBOX).resolve()
    if not root.exists():
        return {"box": box, "root": str(root), "subpath": "", "items": []}
    target = (root / subpath.lstrip("/")).resolve()
    if not str(target).startswith(str(root)) or not target.is_dir():
        raise HTTPException(status_code=400, detail="Carpeta fuera de rango")

    items: list[dict[str, Any]] = []
    for entry in target.iterdir():
        if entry.name.startswith("."):
            continue
        try:
            st = entry.stat()
            rel = str(entry.relative_to(root))
            items.append(
                {
                    "name": entry.name,
                    "rel": rel,
                    "is_dir": entry.is_dir(),
                    "size": 0 if entry.is_dir() else st.st_size,
                    "mtime": st.st_mtime,
                    "ext": entry.suffix.lower(),
                }
            )
        except Exception:
            continue

    items.sort(key=lambda x: (not x["is_dir"], -x["mtime"]))
    return {
        "box": box,
        "root": str(root),
        "subpath": str(target.relative_to(root)) if target != root else "",
        "items": items[:120],
    }


@app.get("/api/drop/download", dependencies=[Depends(require_auth)])
async def api_drop_download(
    box: Literal["inbox", "downloads", "docs", "pics"] = Query(default="inbox"),
    rel: str = Query(...),
    inline: bool = Query(default=False),
) -> FileResponse:
    root = BOX_DIRS.get(box, DROP_INBOX).resolve()
    target = (root / rel.lstrip("/")).resolve()
    if not str(target).startswith(str(root)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    media_type, _ = mimetypes.guess_type(target.name)
    disp = "inline" if inline else "attachment"
    return FileResponse(
        target,
        media_type=media_type or "application/octet-stream",
        filename=target.name if not inline else None,
        headers={"Content-Disposition": f'{disp}; filename="{target.name}"'},
    )


@app.delete("/api/drop/inbox/{filename}", dependencies=[Depends(require_auth)])
async def api_drop_delete_inbox(filename: str) -> dict[str, Any]:
    target = (DROP_INBOX / Path(filename).name).resolve()
    if not str(target).startswith(str(DROP_INBOX.resolve())) or not target.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    target.unlink()
    return {"ok": True}


def _read_ubuntu_clipboard() -> str:
    code = (
        "import tkinter as tk\n"
        "r = tk.Tk(); r.withdraw()\n"
        "try:\n"
        "    print(r.clipboard_get(), end='')\n"
        "except Exception:\n"
        "    pass\n"
        "r.destroy()\n"
    )
    try:
        res = subprocess.run(
            ["/usr/bin/python3", "-c", code],
            env=_desktop_env(),
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        return res.stdout or ""
    except Exception:
        return ""


def _write_ubuntu_clipboard(text: str) -> bool:
    # Keep tk process alive briefly in background so X11/Wayland clipboard manager captures selection ownership
    code = (
        "import sys, time, tkinter as tk\n"
        "txt = sys.stdin.read()\n"
        "r = tk.Tk(); r.withdraw()\n"
        "r.clipboard_clear(); r.clipboard_append(txt); r.update()\n"
        "time.sleep(1.2)\n"
        "r.destroy()\n"
    )
    try:
        proc = subprocess.Popen(
            ["/usr/bin/python3", "-c", code],
            env=_desktop_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(text)
        proc.stdin.close()
        return True
    except Exception:
        return False


def _load_clip_history() -> list[dict[str, Any]]:
    if not CLIP_HISTORY_FILE.exists():
        return []
    try:
        return json.loads(CLIP_HISTORY_FILE.read_text(encoding="utf-8"))[:20]
    except Exception:
        return []


def _push_clip_history(text: str, source: str) -> list[dict[str, Any]]:
    hist = _load_clip_history()
    hist = [h for h in hist if h.get("text") != text]
    hist.insert(0, {"text": text[:4000], "source": source, "ts": time.time()})
    hist = hist[:15]
    CLIP_HISTORY_FILE.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    return hist


@app.get("/api/drop/clipboard", dependencies=[Depends(require_auth)])
async def api_get_clipboard() -> dict[str, Any]:
    live = await asyncio.to_thread(_read_ubuntu_clipboard)
    hist = _load_clip_history()
    return {"live": live[:8000], "history": hist}


@app.post("/api/drop/clipboard", dependencies=[Depends(require_auth)])
async def api_set_clipboard(payload: ClipboardPayload) -> dict[str, Any]:
    txt = payload.text
    if not txt:
        raise HTTPException(status_code=400, detail="Texto vacío")
    await asyncio.to_thread(_write_ubuntu_clipboard, txt)
    hist = _push_clip_history(txt, "iPhone")
    _notify_ubuntu("📋 Ubuntu Drop", f"Copiado al portapapeles desde iPhone ({len(txt)} caracteres)")
    return {"ok": True, "history": hist}


# =====================================================================
# 2. R POCKET LAB (R Console + HD Retina Plot Viewer)
# =====================================================================
@app.post("/api/r/run", dependencies=[Depends(require_auth)])
async def api_r_run(payload: RRunPayload) -> dict[str, Any]:
    code = payload.code.strip()
    if not code:
        raise HTTPException(status_code=400, detail="Escribe código R para ejecutar")
    rscript = shutil.which("Rscript")
    if not rscript:
        raise HTTPException(status_code=500, detail="Rscript no encontrado en Ubuntu")

    run_id = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
    bg_hex = "#0f172a" if payload.dark_plot else "#ffffff"

    with tempfile.TemporaryDirectory(prefix="rpocket_") as tmpd:
        tmp_path = Path(tmpd)
        user_file = tmp_path / "user_code.R"
        wrapper_file = tmp_path / "wrapper.R"
        user_file.write_text(code, encoding="utf-8")

        wrapper_r = f"""
options(width = 76, warn = 1)
plot_pattern <- file.path({json.dumps(str(tmp_path))}, "plot_%03d.png")
grDevices::png(filename = plot_pattern, width = 1560, height = 1080, res = 200, bg = {json.dumps(bg_hex)})
on.exit(try(grDevices::dev.off(), silent = TRUE), add = TRUE)

exprs <- parse(file = {json.dumps(str(user_file))}, keep.source = FALSE)
env <- new.env(parent = globalenv())
for (i in seq_along(exprs)) {{
  res <- withVisible(eval(exprs[[i]], envir = env))
  if (isTRUE(res$visible)) {{
    print(res$value)
  }}
}}
"""
        wrapper_file.write_text(wrapper_r, encoding="utf-8")
        t0 = time.perf_counter()
        proc = await asyncio.create_subprocess_exec(
            rscript,
            "--vanilla",
            str(wrapper_file),
            cwd=str(tmp_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=45.0)
        except asyncio.TimeoutError:
            proc.kill()
            raise HTTPException(status_code=504, detail="Tiempo límite excedido (45s)")

        elapsed_ms = round((time.perf_counter() - t0) * 1000)
        stdout_txt = out_b.decode("utf-8", errors="replace").strip()
        stderr_txt = err_b.decode("utf-8", errors="replace").strip()

        generated_plots: list[str] = []
        for png_file in sorted(tmp_path.glob("plot_*.png")):
            if png_file.stat().st_size > 400:
                out_name = f"rplot_{run_id}_{png_file.name}"
                shutil.copy2(png_file, PLOTS_DIR / out_name)
                generated_plots.append(f"/api/r/plot/{out_name}")

        # Keep gallery tidy (last 30 plots)
        all_saved = sorted(PLOTS_DIR.glob("rplot_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old_p in all_saved[30:]:
            try:
                old_p.unlink()
            except Exception:
                pass

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "elapsed_ms": elapsed_ms,
        "stdout": stdout_txt,
        "stderr": stderr_txt,
        "plots": generated_plots,
    }


@app.get("/api/r/plots", dependencies=[Depends(require_auth)])
async def api_r_plots() -> dict[str, Any]:
    all_saved = sorted(PLOTS_DIR.glob("rplot_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:18]
    return {
        "plots": [
            {"name": p.name, "url": f"/api/r/plot/{p.name}", "mtime": p.stat().st_mtime}
            for p in all_saved
        ]
    }


@app.get("/api/r/plot/{filename}", dependencies=[Depends(require_auth)])
async def api_r_plot_file(filename: str) -> FileResponse:
    target = (PLOTS_DIR / Path(filename).name).resolve()
    if not str(target).startswith(str(PLOTS_DIR.resolve())) or not target.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(target, media_type="image/png")


# =====================================================================
# 3. UBUNTU STREAM DECK & SYSTEM MONITOR
# =====================================================================
def _get_audio_volume() -> dict[str, Any]:
    wpctl = shutil.which("wpctl")
    if wpctl:
        try:
            res = subprocess.run(
                [wpctl, "get-volume", "@DEFAULT_AUDIO_SINK@"],
                env=_desktop_env(),
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            # Example: "Volume: 0.65" or "Volume: 0.65 [MUTED]"
            out = res.stdout.strip()
            m = re.search(r"([0-9]+\.[0-9]+)", out)
            pct = round(float(m.group(1)) * 100) if m else 0
            return {"percent": pct, "muted": "MUTED" in out}
        except Exception:
            pass
    return {"percent": 0, "muted": False}


def _collect_telemetry(prev_net: Optional[tuple[float, int, int]]) -> tuple[dict[str, Any], tuple[float, int, int]]:
    cpu_pct = psutil.cpu_percent(interval=None)
    per_cpu = psutil.cpu_percent(interval=None, percpu=True)
    vm = psutil.virtual_memory()
    du = psutil.disk_usage("/")
    net = psutil.net_io_counters()
    now = time.monotonic()

    rx_kbps = 0.0
    tx_kbps = 0.0
    if prev_net:
        dt = max(now - prev_net[0], 0.1)
        rx_kbps = round((net.bytes_recv - prev_net[1]) / 1024.0 / dt, 1)
        tx_kbps = round((net.bytes_sent - prev_net[2]) / 1024.0 / dt, 1)
    new_net = (now, net.bytes_recv, net.bytes_sent)

    temp_c: Optional[float] = None
    try:
        temps = psutil.sensors_temperatures() or {}
        for entries in temps.values():
            for e in entries:
                if e.current and e.current > 0:
                    temp_c = round(e.current, 1)
                    break
            if temp_c:
                break
    except Exception:
        pass

    batt_info: Optional[dict[str, Any]] = None
    try:
        b = psutil.sensors_battery()
        if b:
            batt_info = {"percent": round(b.percent), "plugged": bool(b.power_plugged)}
    except Exception:
        pass

    procs: list[dict[str, Any]] = []
    my_uid = os.getuid()
    for p in psutil.process_iter(["pid", "name", "uids", "cpu_percent", "memory_info"]):
        try:
            uids = p.info.get("uids")
            if not uids or uids.real != my_uid:
                continue
            mem_mb = round((p.info["memory_info"].rss if p.info.get("memory_info") else 0) / 1048576, 1)
            procs.append(
                {
                    "pid": p.info["pid"],
                    "name": (p.info.get("name") or "proc")[:28],
                    "cpu": round(p.info.get("cpu_percent") or 0.0, 1),
                    "mem_mb": mem_mb,
                }
            )
        except Exception:
            continue

    procs.sort(key=lambda x: (x["cpu"], x["mem_mb"]), reverse=True)
    uptime_h = round((time.time() - psutil.boot_time()) / 3600.0, 1)

    payload = {
        "cpu_pct": round(cpu_pct, 1),
        "cores": len(per_cpu),
        "ram_used_gb": round(vm.used / (1024**3), 1),
        "ram_total_gb": round(vm.total / (1024**3), 1),
        "ram_pct": round(vm.percent, 1),
        "disk_used_gb": round(du.used / (1024**3), 1),
        "disk_total_gb": round(du.total / (1024**3), 1),
        "disk_pct": round(du.percent, 1),
        "rx_kbps": max(0.0, rx_kbps),
        "tx_kbps": max(0.0, tx_kbps),
        "temp_c": temp_c,
        "battery": batt_info,
        "uptime_h": uptime_h,
        "audio": _get_audio_volume(),
        "top_procs": procs[:10],
    }
    return payload, new_net


# Prime psutil CPU counters once
psutil.cpu_percent(interval=None)
for _p in psutil.process_iter(["cpu_percent"]):
    pass


@app.websocket("/ws/deck")
async def ws_deck(ws: WebSocket, token: Optional[str] = Query(default=None)) -> None:
    client_host = (ws.client.host if ws.client else "") or ""
    cookie_tok = ws.cookies.get("pocket_token") or ws.cookies.get("herdr_token")
    if client_host not in ("127.0.0.1", "::1", "localhost") and not (check_token_or_pin(token) or check_token_or_pin(cookie_tok)):
        await ws.close(code=4401)
        return
    await ws.accept()
    prev_net: Optional[tuple[float, int, int]] = None
    try:
        while True:
            data, prev_net = await asyncio.to_thread(_collect_telemetry, prev_net)
            await ws.send_json(data)
            await asyncio.sleep(1.6)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass


@app.post("/api/deck/action", dependencies=[Depends(require_auth)])
async def api_deck_action(payload: DeckActionPayload) -> dict[str, Any]:
    act = payload.action
    env = _desktop_env()
    wpctl = shutil.which("wpctl")

    if act == "vol_up" and wpctl:
        subprocess.run([wpctl, "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], env=env)
        subprocess.run([wpctl, "set-volume", "-l", "1.2", "@DEFAULT_AUDIO_SINK@", "6%+"], env=env)
        return {"ok": True, "msg": "🔊 Volumen +6%"}
    if act == "vol_down" and wpctl:
        subprocess.run([wpctl, "set-volume", "@DEFAULT_AUDIO_SINK@", "6%-"], env=env)
        return {"ok": True, "msg": "🔉 Volumen -6%"}
    if act == "vol_mute" and wpctl:
        subprocess.run([wpctl, "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], env=env)
        return {"ok": True, "msg": "🔇 Silencio alternado"}
    if act == "lock_screen":
        subprocess.Popen(["loginctl", "lock-session"], env=env)
        return {"ok": True, "msg": "🔒 Pantalla de Ubuntu bloqueada"}
    if act == "wake_screen":
        subprocess.Popen(
            ["gdbus", "call", "--session", "--dest", "org.gnome.ScreenSaver", "--object-path", "/org/gnome/ScreenSaver", "--method", "org.gnome.ScreenSaver.SetActive", "false"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True, "msg": "☀️ Señal de despertar pantalla enviada"}
    if act == "screen_blank":
        subprocess.Popen(
            ["gdbus", "call", "--session", "--dest", "org.gnome.ScreenSaver", "--object-path", "/org/gnome/ScreenSaver", "--method", "org.gnome.ScreenSaver.SetActive", "true"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True, "msg": "🌙 Protector/apagado de pantalla activado"}
    if act == "open_drop":
        xdg = shutil.which("xdg-open")
        if xdg:
            subprocess.Popen([xdg, str(DROP_INBOX)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "msg": "📂 Carpeta UbuntuDrop abierta en tu monitor"}
    if act == "notify":
        msg = (payload.message or "Ping desde tu iPhone").strip()[:200]
        _notify_ubuntu("📱 Mensaje desde iPhone", msg)
        return {"ok": True, "msg": "🔔 Notificación mostrada en Ubuntu"}
    if act == "kill_pid" and payload.pid:
        pid = int(payload.pid)
        if pid in (1, os.getpid()):
            raise HTTPException(status_code=400, detail="PID protegido")
        try:
            p = psutil.Process(pid)
            if p.uids().real != os.getuid():
                raise HTTPException(status_code=403, detail="Solo procesos de tu usuario")
            pname = p.name()
            if pname in ("gnome-shell", "systemd", "Xwayland", "pipewire"):
                raise HTTPException(status_code=400, detail=f"Proceso crítico protegido ({pname})")
            p.terminate()
            return {"ok": True, "msg": f"⏹ Señal enviada a {pname} (PID {pid})"}
        except psutil.NoSuchProcess:
            raise HTTPException(status_code=404, detail="El proceso ya terminó")

    raise HTTPException(status_code=400, detail=f"Acción no soportada: {act}")


# =====================================================================
# 4. FHIR POCKET INSPECTOR (HL7 FHIR R4 Explorer & Validator)
# =====================================================================
def _summarize_fhir_resource(res: dict[str, Any]) -> dict[str, Any]:
    rtype = res.get("resourceType", "Unknown")
    rid = res.get("id", "—")
    label = rtype
    codes: list[str] = []

    if rtype == "Patient":
        names = res.get("name") or []
        if names and isinstance(names, list):
            n0 = names[0]
            given = " ".join(n0.get("given") or [])
            fam = n0.get("family") or ""
            label = (f"{given} {fam}".strip()) or n0.get("text") or "Paciente sin nombre"
        gender = res.get("gender") or ""
        bdate = res.get("birthDate") or ""
        if gender or bdate:
            codes.append(f"{gender} {bdate}".strip())
    else:
        code_obj = res.get("code") or res.get("type")
        if isinstance(code_obj, list) and code_obj:
            code_obj = code_obj[0]
        if isinstance(code_obj, dict):
            if code_obj.get("text"):
                label = str(code_obj["text"])
            for c in code_obj.get("coding") or []:
                if isinstance(c, dict):
                    disp = c.get("display") or ""
                    if disp and label == rtype:
                        label = disp
                    sys_short = (c.get("system") or "").split("/")[-1]
                    codes.append(f"{sys_short}:{c.get('code','')}")

    subj = ""
    if isinstance(res.get("subject"), dict):
        subj = res["subject"].get("reference") or res["subject"].get("display") or ""

    val = ""
    if isinstance(res.get("valueQuantity"), dict):
        vq = res["valueQuantity"]
        val = f"{vq.get('value','')} {vq.get('unit') or vq.get('code') or ''}".strip()
    elif res.get("valueString"):
        val = str(res["valueString"])
    elif res.get("status"):
        val = f"status={res['status']}"

    return {
        "resourceType": rtype,
        "id": str(rid),
        "label": str(label)[:90],
        "codes": codes[:4],
        "subject": str(subj)[:50],
        "value": str(val)[:50],
    }


def _analyze_fhir_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"resourceType": "Invalid", "entries": [], "issues": ["El JSON raíz debe ser un objeto {}"]}
    rtype = data.get("resourceType")
    issues: list[str] = []
    if not rtype:
        issues.append("Falta el campo obligatorio 'resourceType' de HL7 FHIR.")

    entries: list[dict[str, Any]] = []
    if rtype == "Bundle":
        btype = data.get("type")
        if not btype:
            issues.append("Un Bundle FHIR requiere el campo 'type' (ej. searchset, transaction, collection).")
        for idx, ent in enumerate(data.get("entry") or []):
            if isinstance(ent, dict) and isinstance(ent.get("resource"), dict):
                r = ent["resource"]
                entries.append(_summarize_fhir_resource(r))
                if not r.get("resourceType"):
                    issues.append(f"entry[{idx}].resource no tiene 'resourceType'.")
    elif rtype:
        entries.append(_summarize_fhir_resource(data))
        if rtype in ("Observation", "Condition", "Procedure") and not data.get("subject"):
            issues.append(f"Advertencia clínica: '{rtype}' no incluye referencia 'subject' (Patient).")
        if rtype == "Observation" and not data.get("status"):
            issues.append("Campo obligatorio R4 faltante en Observation: 'status'.")
        if rtype == "Observation" and not data.get("code"):
            issues.append("Campo obligatorio R4 faltante en Observation: 'code'.")

    return {
        "resourceType": rtype or "Desconocido",
        "total": data.get("total", len(entries)),
        "entries": entries[:50],
        "issues": issues,
        "valid": len(issues) == 0,
    }


@app.post("/api/fhir/query", dependencies=[Depends(require_auth)])
async def api_fhir_query(payload: FhirQueryPayload) -> dict[str, Any]:
    base = payload.base_url.strip().rstrip("/")
    rel = payload.path.strip().lstrip("/")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="URL base debe iniciar con http:// o https://")
    full_url = f"{base}/{rel}" if rel else f"{base}/metadata"

    def _do_get() -> tuple[int, Any, float]:
        t0 = time.perf_counter()
        r = requests.get(
            full_url,
            headers={"Accept": "application/fhir+json, application/json"},
            timeout=15.0,
        )
        ms = round((time.perf_counter() - t0) * 1000)
        return r.status_code, r.json(), ms

    try:
        status_code, data, elapsed_ms = await asyncio.to_thread(_do_get)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error consultando servidor FHIR: {exc}")

    summary = _analyze_fhir_payload(data)
    return {
        "status_code": status_code,
        "elapsed_ms": elapsed_ms,
        "url": full_url,
        "summary": summary,
        "data": data,
    }


@app.post("/api/fhir/validate", dependencies=[Depends(require_auth)])
async def api_fhir_validate(payload: FhirValidatePayload) -> dict[str, Any]:
    try:
        data = json.loads(payload.raw_json)
    except json.JSONDecodeError as exc:
        return {
            "summary": {
                "resourceType": "JSON Inválido",
                "total": 0,
                "entries": [],
                "issues": [f"Error de sintaxis JSON en línea {exc.lineno}, columna {exc.colno}: {exc.msg}"],
                "valid": False,
            },
            "data": None,
        }
    return {"summary": _analyze_fhir_payload(data), "data": data}


@app.get("/api/fhir/local-samples", dependencies=[Depends(require_auth)])
async def api_fhir_local_samples() -> dict[str, Any]:
    # Strictly READ-ONLY scan of sample FHIR JSON files in ~/Documentos/GitHub/*fhir*
    gh_root = (Path.home() / "Documentos/GitHub")
    samples: list[dict[str, Any]] = []
    if not gh_root.exists():
        return {"samples": []}

    for repo in sorted(gh_root.iterdir()):
        if not repo.is_dir() or "fhir" not in repo.name.lower():
            continue
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "target", "renv", ".venv", "_book"}]
            for fn in files:
                if not fn.endswith(".json") or fn.startswith(("package", "tsconfig", "renv")):
                    continue
                p = Path(root) / fn
                try:
                    if p.stat().st_size > 350_000:
                        continue
                    txt = p.read_text(encoding="utf-8", errors="ignore")
                    if '"resourceType"' not in txt:
                        continue
                    samples.append(
                        {
                            "id": str(p.relative_to(gh_root)),
                            "repo": repo.name,
                            "name": p.name,
                            "size": p.stat().st_size,
                        }
                    )
                    if len(samples) >= 35:
                        return {"samples": samples}
                except Exception:
                    continue
    return {"samples": samples}


@app.get("/api/fhir/local-sample-content", dependencies=[Depends(require_auth)])
async def api_fhir_local_sample_content(rel: str = Query(...)) -> dict[str, Any]:
    gh_root = (Path.home() / "Documentos/GitHub").resolve()
    target = (gh_root / rel.lstrip("/")).resolve()
    if not str(target).startswith(str(gh_root)) or not target.is_file() or target.suffix.lower() != ".json":
        raise HTTPException(status_code=404, detail="Recurso no encontrado")
    raw = target.read_text(encoding="utf-8", errors="replace")
    data = json.loads(raw)
    return {"rel": rel, "summary": _analyze_fhir_payload(data), "data": data}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
