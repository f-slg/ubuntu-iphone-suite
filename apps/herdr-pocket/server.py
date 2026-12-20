#!/usr/bin/env python3
"""
Herdr Pocket & Modo Cátedra Server
- Mobile iPhone PWA remote control for Herdr (`hc`) coding agents ("Continua", live screen, keys, git diff, backup agent spawn, ntfy push alerts)
- Modo Cátedra for Quarto RevealJS presentations (slide control, private speaker notes teleprompter, laser pointer, and live QR classroom polls)
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal, Optional

import requests
import segno
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("herdr-pocket")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
DOCS_DIR = (Path.home() / "Documentos")
HC_BIN = (Path.home() / ".local/bin/hc")
QUARTO_BIN = Path("/usr/local/bin/quarto")
PORT = 8788

ADDR_RE = re.compile(r"^[a-zA-Z0-9_./-]{1,48}$")
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
ALLOWED_KEYS = {
    "enter",
    "esc",
    "tab",
    "space",
    "up",
    "down",
    "left",
    "right",
    "backspace",
    "ctrl+c",
    "ctrl+d",
    "y",
    "n",
    "1",
    "2",
    "3",
    "4",
    "5",
}
ALLOWED_SPAWN_AGENTS = {"claude", "codex", "agy", "zsh"}


def load_or_create_config() -> dict[str, Any]:
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and cfg.get("token") and cfg.get("pin"):
                cfg.setdefault("ntfy_topic", "")
                cfg.setdefault("ntfy_server", "https://ntfy.sh")
                return cfg
        except Exception:
            pass
    cfg = {
        "token": secrets.token_urlsafe(24),
        "pin": f"{secrets.randbelow(900000) + 100000}",
        "ntfy_topic": "",
        "ntfy_server": "https://ntfy.sh",
    }
    save_config(cfg)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    with suppress(OSError):
        os.chmod(CONFIG_FILE, 0o600)


CONFIG = load_or_create_config()


def detect_network_ips() -> dict[str, str]:
    ips: dict[str, str] = {}
    # Primary LAN IP
    with suppress(Exception):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips["wifi"] = s.getsockname()[0]
        s.close()
    # Check interfaces for Tailscale (100.x.y.z) or other LAN IPs
    with suppress(Exception):
        out = subprocess.check_output(["ip", "-4", "-br", "addr"], text=True, timeout=2)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3:
                iface, _, cidr = parts[0], parts[1], parts[2]
                ip = cidr.split("/")[0]
                if ip.startswith("127."):
                    continue
                if iface.startswith("tailscale") or ip.startswith("100."):
                    ips["tailscale"] = ip
                elif "wifi" not in ips:
                    ips["wifi"] = ip
    ips.setdefault("wifi", "127.0.0.1")
    return ips


def detect_tailscale_https() -> Optional[dict[str, Any]]:
    """Return active Tailscale MagicDNS HTTPS serve mapping if configured."""
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return None
    with suppress(Exception):
        st_raw = subprocess.check_output([ts_bin, "status", "--json"], text=True, timeout=1.5)
        st = json.loads(st_raw)
        domains = st.get("CertDomains") or []
        if not domains:
            return None
        domain = str(domains[0]).strip().rstrip(".")
        srv_raw = subprocess.check_output([ts_bin, "serve", "status", "--json"], text=True, timeout=1.5)
        srv = json.loads(srv_raw) or {}
        web = srv.get("Web") or {}
        if not web:
            return None
        return {
            "domain": domain,
            "herdr_port": 8443,
            "vscode_port": 8444,
            "suite_port": 8445,
            "gps_port": 8446,
        }
    return None


def sign_quick_action(action: str, addr: str, exp: int, secret: Optional[str] = None) -> str:
    key = (secret if secret is not None else CONFIG["token"]).encode("utf-8")
    msg = f"ntfy-qa-v1:{action}:{addr}:{exp}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_quick_action(
    action: str,
    addr: str,
    exp: int,
    sig: str,
    now_ts: Optional[int] = None,
    secret: Optional[str] = None,
) -> bool:
    if not sig or not action or not addr:
        return False
    curr = int(time.time()) if now_ts is None else int(now_ts)
    if int(exp) < curr:
        return False
    expected = sign_quick_action(action, addr, int(exp), secret=secret)
    return hmac.compare_digest(expected, sig.strip())


def preferred_herdr_origin() -> str:
    ts_https = detect_tailscale_https()
    if ts_https:
        return f"https://{ts_https['domain']}:{ts_https['herdr_port']}"
    ips = detect_network_ips()
    host_ip = ips.get("tailscale") or ips.get("wifi") or "127.0.0.1"
    return f"http://{host_ip}:{PORT}"


def build_ntfy_payload(
    term: dict[str, Any],
    snippet: str = "",
    base_origin: Optional[str] = None,
    ttl_sec: int = 7200,
) -> Optional[dict[str, Any]]:
    from urllib.parse import quote

    topic = (CONFIG.get("ntfy_topic") or "").strip()
    if not topic:
        return None
    addr = str(term.get("address") or "test").strip()
    where = str(term.get("where") or addr).strip()
    agent = str(term.get("agent") or "agente").strip()
    status = str(term.get("status") or "blocked").upper()
    origin = (base_origin or preferred_herdr_origin()).rstrip("/")
    exp = int(time.time()) + ttl_sec

    def _qa_url(act: str) -> str:
        sig = sign_quick_action(act, addr, exp)
        return f"{origin}/api/quick-action/{act}?addr={quote(addr)}&exp={exp}&sig={sig}"

    url_open = _qa_url("open")
    url_cont = _qa_url("continue")
    url_enter = _qa_url("enter")

    clean_snip = snippet.strip()
    if clean_snip:
        msg = f"[{agent} · {addr}]\n{clean_snip[:240]}"
    else:
        msg = f"Agente {agent} ({addr}) detenido esperando confirmación. Mantén presionada esta alerta para responder."

    return {
        "topic": topic,
        "title": f"Herdr {status}: {where}",
        "message": msg,
        "priority": 4,
        "tags": ["warning", "robot"],
        "click": url_open,
        "actions": [
            {"action": "view", "label": "Continua", "url": url_cont, "clear": True},
            {"action": "view", "label": "Aprobar (Enter)", "url": url_enter, "clear": True},
            {"action": "view", "label": "Ver consola", "url": url_open},
        ],
    }


def make_qr_svg(url: str, scale: int = 5) -> str:
    qr = segno.make(url, micro=False)
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=scale, border=2, dark="#0f172a", light="#ffffff", xmldecl=False)
    return buf.getvalue().decode("utf-8")


def is_local_request(req: Request) -> bool:
    host = (req.client.host if req.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost")


def check_token_value(val: Optional[str]) -> bool:
    if not val:
        return False
    clean = val.strip()
    return secrets.compare_digest(clean, CONFIG["token"]) or secrets.compare_digest(clean, CONFIG["pin"])


async def require_admin(
    request: Request,
    x_herdr_token: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
) -> None:
    if check_token_value(x_herdr_token) or check_token_value(token):
        return
    cookie_tok = request.cookies.get("herdr_token")
    if check_token_value(cookie_tok):
        return
    raise HTTPException(status_code=401, detail="PIN o token requerido")


# --- Herdr CLI Runner ---
async def run_hc(*args: str, timeout: float = 12.0) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["PATH"] = f"{Path.home()}/.local/bin:{env.get('PATH', '')}"
    proc = await asyncio.create_subprocess_exec(
        str(HC_BIN),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError(f"hc {' '.join(args[:2])} excedió el tiempo de espera")
    return (
        proc.returncode or 0,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _terminal_sort_key(t: dict[str, Any]) -> tuple[int, str, str]:
    status = t.get("status") or ""
    agent = t.get("agent") or ""
    if status in ("blocked", "error"):
        prio = 0
    elif status == "working":
        prio = 1
    elif agent != "zsh":
        prio = 2
    else:
        prio = 3
    return (prio, (t.get("where") or "").lower(), t.get("address") or "")


async def list_herdr_terminals() -> list[dict[str, Any]]:
    code, out, err = await run_hc("ls", "--json", timeout=6.0)
    if code != 0:
        raise RuntimeError(err.strip() or "Error ejecutando hc ls")
    data = json.loads(out)
    terms = data.get("terminals") or []
    terms.sort(key=_terminal_sort_key)
    return terms


# --- State Managers ---
class AdminHub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.last_statuses: dict[str, str] = {}
        self.last_terminals: list[dict[str, Any]] = []
        self._task: Optional[asyncio.Task[None]] = None
        self._stopping = False

    def start(self) -> None:
        self._stopping = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._monitor_loop(), name="herdr-monitor")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._task

    async def broadcast(self, msg: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def _send_ntfy_push(self, term: dict[str, Any], snippet: str = "") -> bool:
        payload = build_ntfy_payload(term, snippet=snippet)
        if not payload:
            return False
        server = (CONFIG.get("ntfy_server") or "https://ntfy.sh").rstrip("/")
        with suppress(Exception):
            r = requests.post(
                server,
                json=payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
                timeout=6,
            )
            return r.ok
        return False

    async def _capture_prompt_snippet(self, addr: str) -> str:
        if not addr or not ADDR_RE.match(addr):
            return ""
        with suppress(Exception):
            code, out, _ = await run_hc("read", "--json", "--lines", "14", addr, timeout=3.5)
            if code == 0 and out:
                txt = ANSI_ESCAPE_RE.sub("", json.loads(out).get("text") or "")
                lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                return "\n".join(lines[-3:])
        return ""

    async def _monitor_loop(self) -> None:
        initialized = False
        while not self._stopping:
            try:
                terms = await list_herdr_terminals()
                self.last_terminals = terms
                newly_blocked: list[dict[str, Any]] = []

                current_map: dict[str, str] = {}
                for t in terms:
                    addr = t.get("address", "")
                    st = t.get("status") or t.get("state") or ""
                    current_map[addr] = st
                    prev = self.last_statuses.get(addr)
                    if initialized and st in ("blocked", "error") and prev != st:
                        newly_blocked.append(t)

                self.last_statuses = current_map
                initialized = True

                if self.clients:
                    await self.broadcast({"type": "terminals", "terminals": terms})

                for t in newly_blocked:
                    logger.info("Alert: terminal %s (%s) entered %s", t.get("address"), t.get("where"), t.get("status"))
                    await self.broadcast({"type": "alert", "terminal": t})
                    snip = await self._capture_prompt_snippet(str(t.get("address") or ""))
                    await asyncio.to_thread(self._send_ntfy_push, t, snip)
            except Exception as exc:
                logger.debug("Monitor loop note: %s", exc)
            await asyncio.sleep(3.0)


class CatedraHub:
    def __init__(self) -> None:
        self.remotes: set[WebSocket] = set()
        self.projectors: set[WebSocket] = set()

        # Deck registry: deck_id -> Path to HTML file
        self.decks: dict[str, dict[str, Any]] = {}
        self.active_deck_id: str = "__demo__"

        # Live slide state reported by projector
        self.slide_state: dict[str, Any] = {
            "deck_id": "__demo__",
            "indexh": 0,
            "indexv": 0,
            "total": 5,
            "title": "Modo Cátedra · Listo",
            "notes": "Abre la vista de Proyector en Ubuntu para sincronizar diapositivas y ver tus notas privadas aquí.",
            "paused": False,
            "overview": False,
        }

        # Active classroom QR poll
        self.poll: Optional[dict[str, Any]] = None
        self.poll_voters: set[str] = set()

    def scan_presentations(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = [
            {
                "id": "__demo__",
                "title": "🎓 Demo Interactiva: Epidemiología, FHIR & R",
                "kind": "html",
                "path": "Integrada",
                "url": "/demo-slides",
            }
        ]
        self.decks = {"__demo__": found[0]}

        skip_dirs = {".git", "_freeze", "node_modules", ".venv", "renv", "__pycache__", ".quarto", ".herdr"}
        if not DOCS_DIR.exists():
            return found

        candidates: list[Path] = []
        for root, dirs, files in os.walk(DOCS_DIR):
            rel_parts = Path(root).relative_to(DOCS_DIR).parts
            if len(rel_parts) > 4:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            for fn in files:
                if fn.endswith((".html", ".qmd")):
                    candidates.append(Path(root) / fn)

        candidates.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)

        for p in candidates:
            if len(found) >= 35:
                break
            try:
                if p.suffix == ".html":
                    if p.stat().st_size > 15_000_000:
                        continue
                    head = p.read_text(encoding="utf-8", errors="ignore")[:35000]
                    if "reveal" not in head.lower():
                        continue
                    m_title = re.search(r"<title>(.*?)</title>", head, re.I | re.S)
                    title = (m_title.group(1).strip() if m_title else p.stem) or p.stem
                    deck_id = f"html-{abs(hash(str(p))) % 10000000}"
                    item = {
                        "id": deck_id,
                        "title": f"📊 {title[:65]}",
                        "kind": "html",
                        "path": str(p),
                        "dir": str(p.parent),
                        "filename": p.name,
                        "url": f"/deck/{deck_id}/{p.name}",
                    }
                    self.decks[deck_id] = item
                    found.append(item)
                elif p.suffix == ".qmd":
                    head = p.read_text(encoding="utf-8", errors="ignore")[:4000]
                    if "revealjs" not in head.lower():
                        continue
                    m_title = re.search(r'^\s*title:\s*["\']?(.*?)["\']?\s*$', head, re.M)
                    title = (m_title.group(1).strip() if m_title else p.stem) or p.stem
                    deck_id = f"qmd-{abs(hash(str(p))) % 10000000}"
                    html_twin = p.with_suffix(".html")
                    item = {
                        "id": deck_id,
                        "title": f"📝 {title[:60]} (.qmd)",
                        "kind": "qmd",
                        "path": str(p),
                        "has_compiled_html": html_twin.exists(),
                    }
                    self.decks[deck_id] = item
                    found.append(item)
            except Exception:
                continue
        return found

    def poll_public_dict(self) -> Optional[dict[str, Any]]:
        if not self.poll:
            return None
        ips = detect_network_ips()
        host_ip = ips.get("wifi") or "127.0.0.1"
        vote_url = f"http://{host_ip}:{PORT}/vote"
        total_votes = sum(self.poll["counts"])
        return {
            **self.poll,
            "total_votes": total_votes,
            "vote_url": vote_url,
            "qr_svg": make_qr_svg(vote_url, scale=5),
        }

    async def broadcast_all(self, msg: dict[str, Any]) -> None:
        for group in (self.remotes, self.projectors):
            dead: list[WebSocket] = []
            for ws in list(group):
                try:
                    await ws.send_json(msg)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                group.discard(ws)

    async def send_to_projectors(self, msg: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.projectors):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.projectors.discard(ws)

    async def send_to_remotes(self, msg: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.remotes):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.remotes.discard(ws)


admin_hub = AdminHub()
catedra_hub = CatedraHub()


# --- Pydantic Models ---
class AuthPayload(BaseModel):
    pin_or_token: str


class SendPayload(BaseModel):
    address: str
    text: str = Field(..., min_length=1, max_length=8000)
    force: bool = False


class KeysPayload(BaseModel):
    address: str
    keys: list[str] = Field(..., min_length=1, max_length=10)


class AddressPayload(BaseModel):
    address: str


class SpawnPayload(BaseModel):
    address: Optional[str] = None
    cwd: Optional[str] = None
    agent: Literal["claude", "codex", "agy", "zsh"] = "claude"
    prompt: str = Field(default="", max_length=4000)


class NtfyConfigPayload(BaseModel):
    ntfy_topic: str = Field(default="", max_length=100)
    ntfy_server: str = Field(default="https://ntfy.sh", max_length=160)


class SelectDeckPayload(BaseModel):
    deck_id: str


class PollStartPayload(BaseModel):
    question: str = Field(..., min_length=1, max_length=220)
    options: list[str] = Field(..., min_length=2, max_length=6)


class VotePayload(BaseModel):
    option_index: int = Field(..., ge=0, le=5)
    voter_id: str = Field(default="", max_length=64)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    catedra_hub.scan_presentations()
    admin_hub.start()
    ips = detect_network_ips()
    logger.info(
        "Herdr Pocket ready! Wi-Fi URL: http://%s:%d/?token=%s (PIN: %s)",
        ips.get("wifi"),
        PORT,
        CONFIG["token"],
        CONFIG["pin"],
    )
    try:
        yield
    finally:
        await admin_hub.stop()


app = FastAPI(title="Herdr Pocket & Modo Cátedra", lifespan=lifespan)


# --- HTML Pages ---
@app.get("/")
async def page_mobile() -> FileResponse:
    return FileResponse(
        BASE_DIR / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/projector")
async def page_projector() -> FileResponse:
    return FileResponse(
        BASE_DIR / "projector.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/demo-slides")
async def page_demo_slides() -> FileResponse:
    return FileResponse(
        BASE_DIR / "demo_slides.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/vote")
async def page_vote() -> FileResponse:
    return FileResponse(
        BASE_DIR / "vote.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/manifest.json")
async def pwa_manifest() -> JSONResponse:
    return JSONResponse(
        {
            "name": "Herdr Pocket & Cátedra",
            "short_name": "HerdrPocket",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#090d16",
            "theme_color": "#090d16",
            "icons": [
                {"src": "/apple-touch-icon.png?v=2", "sizes": "180x180", "type": "image/png"},
                {"src": "/icon-512.png?v=2", "sizes": "512x512", "type": "image/png"},
                {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
            ],
        }
    )


@app.get("/icon.svg")
async def app_icon() -> FileResponse:
    return FileResponse(BASE_DIR / "icon.svg", media_type="image/svg+xml")


@app.get("/apple-touch-icon.png")
async def apple_touch_icon() -> FileResponse:
    return FileResponse(
        BASE_DIR / "icon-180.png",
        media_type="image/png",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/icon-512.png")
async def icon_512_png() -> FileResponse:
    return FileResponse(
        BASE_DIR / "icon-512.png",
        media_type="image/png",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/instalar-apps.mobileconfig")
async def download_ios_webclips(
    request: Request,
    token: Optional[str] = Query(default=None),
) -> Response:
    import plistlib

    cookie_tok = request.cookies.get("herdr_token")
    if not (is_local_request(request) or check_token_value(token) or check_token_value(cookie_tok)):
        raise HTTPException(status_code=401, detail="No autorizado")

    host_hdr = (request.headers.get("host") or "").split(":")[0].strip()
    ips = detect_network_ips()
    ts_https = detect_tailscale_https()
    use_ts_https = bool(ts_https and (host_hdr.endswith(".ts.net") or request.query_params.get("https") == "1"))

    herdr_icon = (BASE_DIR / "icon-180.png").read_bytes()

    def _icon(path_str: str) -> bytes:
        p = Path(path_str)
        return p.read_bytes() if p.exists() else herdr_icon

    tok = CONFIG["token"]
    if use_ts_https and ts_https:
        dom = ts_https["domain"]
        herdr_u = f"https://{dom}:{ts_https['herdr_port']}/?token={tok}"
        vsc_u = f"https://{dom}:{ts_https['vscode_port']}/?folder={Path.home()}/Documentos/GitHub"
        suite_base = f"https://{dom}:{ts_https['suite_port']}"
        gps_u = f"https://{dom}:{ts_https['gps_port']}/?token={tok}"
        ident_host = dom
    else:
        host_ip = host_hdr if host_hdr and host_hdr not in ("127.0.0.1", "localhost") else (ips.get("tailscale") or ips.get("wifi") or "127.0.0.1")
        herdr_u = f"http://{host_ip}:{PORT}/?token={tok}"
        vsc_u = f"http://{host_ip}:8795/?folder={Path.home()}/Documentos/GitHub"
        suite_base = f"http://{host_ip}:8796"
        gps_u = f"http://{host_ip}:8765/?token={tok}"
        ident_host = host_ip

    clips_spec = [
        ("herdr.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c001", "Herdr Pocket", herdr_u, herdr_icon),
        ("vscode.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c002", "VS Code", vsc_u, _icon(f"{Path.home()}/vscode-mobile/icon-180.png")),
        ("drop.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c003", "Ubuntu Drop", f"{suite_base}/drop?token={tok}", _icon(f"{Path.home()}/ubuntu-pocket-suite/icons/drop-180.png")),
        ("rpocket.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c004", "R Pocket", f"{suite_base}/r?token={tok}", _icon(f"{Path.home()}/ubuntu-pocket-suite/icons/r-180.png")),
        ("deck.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c005", "Ubuntu Deck", f"{suite_base}/deck?token={tok}", _icon(f"{Path.home()}/ubuntu-pocket-suite/icons/deck-180.png")),
        ("gps3d.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c006", "GPS 3D", gps_u, _icon(f"{Path.home()}/ios-gps-map/icon-180.png")),
        ("fhir.v3", "a1b2c3d4-3333-4e94-8b31-2a9f5d83c007", "FHIR Pocket", f"{suite_base}/fhir?token={tok}", _icon(f"{Path.home()}/ubuntu-pocket-suite/icons/fhir-180.png")),
    ]

    payload_content = [
        {
            "FullScreen": True,
            "Icon": ico_bytes,
            "IgnoreManifestScope": True,
            "IsRemovable": True,
            "Label": label,
            "PayloadDescription": f"App {label} a pantalla completa",
            "PayloadDisplayName": f"App {label}",
            "PayloadIdentifier": f"io.ubuntu.pocket.webclip.{cid}",
            "PayloadType": "com.apple.webClip.managed",
            "PayloadUUID": cuuid,
            "PayloadVersion": 1,
            "Precomposed": True,
            "URL": app_url,
        }
        for cid, cuuid, label, app_url, ico_bytes in clips_spec
    ]

    profile = {
        "PayloadDisplayName": "Ubuntu Suite Completa (7 Apps iPhone)",
        "PayloadDescription": "Instala Herdr Pocket, VS Code, Ubuntu Drop, R Pocket, Ubuntu Deck, GPS 3D y FHIR Pocket a pantalla completa.",
        "PayloadIdentifier": f"io.ubuntu.pocket.webclips.{ident_host.replace('.', '-')}",
        "PayloadOrganization": "Ubuntu Workstation",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": "7b2e6a14-5c91-4d83-9a20-1f8e4c72b901",
        "PayloadVersion": 1,
        "PayloadContent": payload_content,
    }

    xml_bytes = plistlib.dumps(profile, fmt=plistlib.FMT_XML)
    return Response(
        content=xml_bytes,
        media_type="application/x-apple-aspen-config",
        headers={"Content-Disposition": 'attachment; filename="ubuntu-apps.mobileconfig"'},
    )


# --- Auth & Pairing Endpoints ---
@app.post("/api/auth/login")
async def api_login(payload: AuthPayload, response: Response) -> dict[str, Any]:
    if not check_token_value(payload.pin_or_token):
        await asyncio.sleep(0.35)
        raise HTTPException(status_code=401, detail="PIN incorrecto")
    response.set_cookie("herdr_token", CONFIG["token"], max_age=86400 * 90, httponly=False, samesite="lax")
    return {"ok": True, "token": CONFIG["token"]}


def get_vscode_mobile_info() -> dict[str, Any]:
    ips = detect_network_ips()
    host_ip = ips.get("tailscale") or ips.get("wifi") or "127.0.0.1"
    wifi_ip = ips.get("wifi") or host_ip
    default_folder = f"{Path.home()}/Documentos/GitHub"
    url = f"http://{wifi_ip}:8795/?folder={default_folder}"
    return {
        "port": 8795,
        "pin": CONFIG.get("pin", "000000"),
        "default_folder": default_folder,
        "url": url,
        "qr_svg": make_qr_svg(url, scale=6),
    }


@app.get("/api/vscode/info", dependencies=[Depends(require_admin)])
async def api_vscode_info() -> dict[str, Any]:
    # Ensure systemd user service is running when requested
    subprocess.Popen(
        ["systemctl", "--user", "start", "vscode-mobile.service"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return get_vscode_mobile_info()


@app.get("/vscode-qr", response_class=HTMLResponse)
async def page_vscode_qr(request: Request) -> HTMLResponse:
    if not (is_local_request(request) or check_token_value(request.cookies.get("herdr_token"))):
        raise HTTPException(status_code=401, detail="Solo disponible desde Ubuntu local")
    info = get_vscode_mobile_info()
    url = info["url"]
    pin = info["pin"]
    qr = info["qr_svg"]
    html = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>Enlazar VS Code en tu iPhone</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#090d16; color:#f8fafc; font-family:system-ui,-apple-system,sans-serif; }}
  .box {{ background:#111827; border:1px solid #1f2937; border-radius:22px; padding:26px 30px;
          max-width:440px; text-align:center; box-shadow:0 20px 50px rgba(0,0,0,.55); }}
  .qr {{ background:#fff; padding:12px; border-radius:16px; display:inline-block; margin:14px 0; }}
  .qr svg {{ display:block; }}
  .pin {{ font-size:18px; font-weight:800; color:#fde68a; margin:6px 0 4px; }}
  .url {{ font-size:12.5px; color:#38bdf8; word-break:break-all; background:#0b1120; padding:10px;
          border-radius:10px; margin-top:10px; font-family:ui-monospace,monospace; }}
  .steps {{ text-align:left; font-size:13.5px; color:#cbd5e1; line-height:1.55; margin-top:12px; }}
</style></head>
<body><div class="box">
  <div style="font-size:21px;font-weight:800;">💻 VS Code Local en tu iPhone</div>
  <div style="font-size:13px;color:#94a3b8;margin-top:4px;">Compatible 100% con Safari iOS (HTTP LAN & Tailscale)</div>
  <div class="qr">{qr}</div>
  <div class="pin">🔑 PIN de acceso: {pin}</div>
  <div class="steps">
    1️⃣ Escanea el QR (o recarga la pestaña que ya abriste en tu iPhone).<br/>
    2️⃣ Ingresa una sola vez tu PIN <b>{pin}</b> (queda guardado 90 días).<br/>
    3️⃣ En Safari toca <b>Compartir → Agregar a pantalla de inicio</b>.
  </div>
  <div class="url">{url}</div>
</div></body></html>"""
    return HTMLResponse(html)


@app.get("/api/pairing-info")
async def api_pairing_info(
    request: Request,
    x_herdr_token: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    if not (is_local_request(request) or check_token_value(x_herdr_token) or check_token_value(token)):
        raise HTTPException(status_code=401, detail="No autorizado")
    ips = detect_network_ips()
    urls: dict[str, Any] = {}
    for net_name, ip in ips.items():
        u = f"http://{ip}:{PORT}/?token={CONFIG['token']}"
        urls[net_name] = {"ip": ip, "url": u, "qr_svg": make_qr_svg(u, scale=5)}
    ts_https = detect_tailscale_https()
    if ts_https:
        dom = ts_https["domain"]
        u_https = f"https://{dom}:{ts_https['herdr_port']}/?token={CONFIG['token']}"
        urls["tailscale_https"] = {"ip": f"{dom}:{ts_https['herdr_port']}", "url": u_https, "qr_svg": make_qr_svg(u_https, scale=5)}
    return {
        "pin": CONFIG["pin"],
        "token": CONFIG["token"],
        "port": PORT,
        "networks": urls,
        "tailscale_https": ts_https,
        "vscode": get_vscode_mobile_info(),
        "ntfy_topic": CONFIG.get("ntfy_topic", ""),
        "ntfy_server": CONFIG.get("ntfy_server", "https://ntfy.sh"),
    }


@app.post("/api/settings/ntfy", dependencies=[Depends(require_admin)])
async def api_save_ntfy(payload: NtfyConfigPayload) -> dict[str, Any]:
    CONFIG["ntfy_topic"] = payload.ntfy_topic.strip()
    CONFIG["ntfy_server"] = payload.ntfy_server.strip() or "https://ntfy.sh"
    save_config(CONFIG)
    return {"ok": True, "ntfy_topic": CONFIG["ntfy_topic"]}


@app.post("/api/settings/ntfy-generate", dependencies=[Depends(require_admin)])
async def api_generate_ntfy_topic() -> dict[str, Any]:
    topic = f"herdr-{secrets.token_hex(8)}"
    CONFIG["ntfy_topic"] = topic
    CONFIG.setdefault("ntfy_server", "https://ntfy.sh")
    save_config(CONFIG)
    srv_host = CONFIG["ntfy_server"].replace("https://", "").replace("http://", "").rstrip("/")
    return {"ok": True, "ntfy_topic": topic, "subscribe_url": f"ntfy://{srv_host}/{topic}"}


@app.post("/api/settings/ntfy-test", dependencies=[Depends(require_admin)])
async def api_test_ntfy() -> dict[str, Any]:
    topic = (CONFIG.get("ntfy_topic") or "").strip()
    if not topic:
        raise HTTPException(status_code=400, detail="Configura o genera primero un nombre de canal ntfy.")
    dummy = {"address": "test", "where": "Prueba accionable Herdr Pocket", "agent": "claude", "status": "blocked"}
    ok = await asyncio.to_thread(
        admin_hub._send_ntfy_push,
        dummy,
        "¿Deseas continuar con la ejecución de prueba? Mantén presionada esta notificación.",
    )
    if not ok:
        raise HTTPException(status_code=502, detail="No se pudo publicar en el servidor ntfy.")
    return {"ok": True}


@app.api_route("/api/quick-action/{action}", methods=["GET", "POST"])
async def api_quick_action(
    action: Literal["continue", "proceed", "enter", "open"],
    request: Request,
    addr: str = Query(...),
    exp: int = Query(...),
    sig: str = Query(...),
) -> Response:
    if not verify_quick_action(action, addr, exp, sig):
        raise HTTPException(status_code=403, detail="Firma de acción rápida inválida o expirada")

    from urllib.parse import quote

    if action == "open":
        target_url = "/" if addr == "test" else f"/?term={quote(addr)}"
        resp = RedirectResponse(url=target_url, status_code=302)
        resp.set_cookie("herdr_token", CONFIG["token"], max_age=86400 * 90, httponly=False, samesite="lax")
        return resp

    if addr != "test":
        clean_addr = _validate_addr(addr)
        if action == "continue":
            code, out, err = await run_hc("send", "--json", "--force", clean_addr, "continua", timeout=10.0)
        elif action == "proceed":
            code, out, err = await run_hc("send", "--json", "--force", clean_addr, "si procede", timeout=10.0)
        else:
            code, out, err = await run_hc("keys", "--json", clean_addr, "enter", timeout=8.0)
        if code != 0:
            raise HTTPException(status_code=502, detail=(err or out or "Error ejecutando acción en Herdr").strip())
        label_done = f"Orden '{action}' enviada a {clean_addr}"
        open_href = f"/?term={quote(clean_addr)}"
    else:
        label_done = f"Prueba exitosa: acción '{action}' verificada con firma HMAC-SHA256"
        open_href = "/"

    if request.method == "POST":
        return JSONResponse({"ok": True, "action": action, "address": addr, "detail": label_done})

    html = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
    <title>Acción Herdr enviada</title>
    <style>body{{margin:0;height:100dvh;display:flex;align-items:center;justify-content:center;background:#090d16;color:#f8fafc;font-family:-apple-system,system-ui,sans-serif;padding:20px;}}
    .card{{background:#111827;border:1px solid rgba(34,197,94,.45);border-radius:20px;padding:24px;max-width:360px;text-align:center;display:flex;flex-direction:column;gap:14px;}}
    a{{background:#22c55e;color:#04130a;font-weight:800;text-decoration:none;padding:12px;border-radius:12px;font-size:14.5px;}}</style></head>
    <body><div class="card">
      <div style="font-size:18px;font-weight:800;color:#86efac;">Acción ejecutada</div>
      <div style="font-size:13.5px;color:#cbd5e1;line-height:1.45;">{label_done}</div>
      <a href="{open_href}">Abrir consola en Herdr Pocket</a>
    </div></body></html>"""
    resp_html = HTMLResponse(html)
    resp_html.set_cookie("herdr_token", CONFIG["token"], max_age=86400 * 90, httponly=False, samesite="lax")
    return resp_html


# --- Herdr Control Endpoints ---
def _validate_addr(addr: str) -> str:
    clean = addr.strip()
    if not ADDR_RE.match(clean):
        raise HTTPException(status_code=400, detail="Dirección de terminal inválida")
    return clean


@app.get("/api/herdr/terminals", dependencies=[Depends(require_admin)])
async def api_terminals() -> dict[str, Any]:
    terms = await list_herdr_terminals()
    admin_hub.last_terminals = terms
    return {"terminals": terms}


@app.get("/api/herdr/read/{address}", dependencies=[Depends(require_admin)])
async def api_read_terminal(address: str, lines: int = Query(default=90, ge=0, le=500)) -> dict[str, Any]:
    addr = _validate_addr(address)
    code, out, err = await run_hc("read", "--json", "--lines", str(lines), addr, timeout=8.0)
    if code != 0:
        raise HTTPException(status_code=502, detail=err.strip() or f"No se pudo leer {addr}")
    data = json.loads(out)
    clean_txt = ANSI_ESCAPE_RE.sub("", data.get("text") or "")
    return {"address": addr, "text": clean_txt, "complete": data.get("complete", True)}


@app.post("/api/herdr/send", dependencies=[Depends(require_admin)])
async def api_send_terminal(payload: SendPayload) -> dict[str, Any]:
    addr = _validate_addr(payload.address)
    args = ["send", "--json"]
    if payload.force:
        args.append("--force")
    args.extend([addr, payload.text])
    code, out, err = await run_hc(*args, timeout=12.0)
    if code != 0:
        # Surface helpful hint if blocked and force wasn't used
        msg = err.strip() or out.strip() or "Error enviando texto"
        raise HTTPException(status_code=409, detail=msg)
    with suppress(Exception):
        return {"ok": True, "result": json.loads(out)}
    return {"ok": True, "raw": out}


@app.post("/api/herdr/keys", dependencies=[Depends(require_admin)])
async def api_keys_terminal(payload: KeysPayload) -> dict[str, Any]:
    addr = _validate_addr(payload.address)
    keys = [k.strip().lower() for k in payload.keys if k.strip()]
    for k in keys:
        if k not in ALLOWED_KEYS:
            raise HTTPException(status_code=400, detail=f"Tecla no permitida: {k}")
    code, out, err = await run_hc("keys", "--json", addr, *keys, timeout=8.0)
    if code != 0:
        raise HTTPException(status_code=502, detail=err.strip() or "Error enviando teclas")
    return {"ok": True}


@app.post("/api/herdr/interrupt", dependencies=[Depends(require_admin)])
async def api_interrupt_terminal(payload: AddressPayload) -> dict[str, Any]:
    addr = _validate_addr(payload.address)
    code, out, err = await run_hc("interrupt", "--json", addr, timeout=8.0)
    if code != 0:
        raise HTTPException(status_code=502, detail=err.strip() or "Error interrumpiendo terminal")
    return {"ok": True}


@app.get("/api/herdr/git/{address}", dependencies=[Depends(require_admin)])
async def api_terminal_git(address: str) -> dict[str, Any]:
    addr = _validate_addr(address)
    terms = admin_hub.last_terminals or await list_herdr_terminals()
    target = next((t for t in terms if t.get("address") == addr), None)
    if not target or not target.get("cwd"):
        raise HTTPException(status_code=404, detail="Carpeta de terminal no encontrada")
    cwd = Path(target["cwd"])
    if not cwd.is_dir():
        raise HTTPException(status_code=404, detail="El directorio no existe")

    async def _git(*gargs: str) -> str:
        p = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(cwd),
            *gargs,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        o, e = await asyncio.wait_for(p.communicate(), timeout=6.0)
        return (o.decode("utf-8", errors="replace") or e.decode("utf-8", errors="replace")).strip()

    status_txt = await _git("status", "-sb")
    diff_stat = await _git("diff", "--stat", "--no-color")
    diff_txt = await _git("diff", "--no-color")
    if len(diff_txt) > 26000:
        diff_txt = diff_txt[:26000] + "\n\n... [Diff truncado a 26 KB para vista móvil] ..."
    return {
        "cwd": str(cwd),
        "status": status_txt,
        "stat": diff_stat,
        "diff": diff_txt,
    }


@app.post("/api/herdr/spawn", dependencies=[Depends(require_admin)])
async def api_spawn_agent(payload: SpawnPayload) -> dict[str, Any]:
    if payload.agent not in ALLOWED_SPAWN_AGENTS:
        raise HTTPException(status_code=400, detail="Agente no permitido")
    target_cwd: Optional[Path] = None
    if payload.address:
        addr = _validate_addr(payload.address)
        terms = admin_hub.last_terminals or await list_herdr_terminals()
        t = next((x for x in terms if x.get("address") == addr), None)
        if t and t.get("cwd"):
            target_cwd = Path(t["cwd"])
    elif payload.cwd:
        cand = Path(payload.cwd).resolve()
        if str(cand).startswith(str(Path.home())) and cand.is_dir():
            target_cwd = cand
    if target_cwd is None or not target_cwd.is_dir():
        raise HTTPException(status_code=400, detail="Directorio inválido para lanzar agente")

    args = ["run", "--bg", "--json", "--cwd", str(target_cwd), payload.agent]
    if payload.prompt.strip():
        args.append(payload.prompt.strip())
    code, out, err = await run_hc(*args, timeout=15.0)
    if code != 0:
        raise HTTPException(status_code=502, detail=err.strip() or "No se pudo lanzar el agente")
    with suppress(Exception):
        return {"ok": True, "spawned": json.loads(out)}
    return {"ok": True, "raw": out}


# --- Modo Cátedra Endpoints ---
@app.get("/api/catedra/decks", dependencies=[Depends(require_admin)])
async def api_catedra_decks(refresh: bool = False) -> dict[str, Any]:
    decks = catedra_hub.scan_presentations() if refresh or not catedra_hub.decks else list(catedra_hub.decks.values())
    return {
        "decks": decks,
        "active_deck_id": catedra_hub.active_deck_id,
        "slide_state": catedra_hub.slide_state,
        "projectors_connected": len(catedra_hub.projectors),
        "poll": catedra_hub.poll_public_dict(),
    }


@app.post("/api/catedra/select-deck", dependencies=[Depends(require_admin)])
async def api_select_deck(payload: SelectDeckPayload) -> dict[str, Any]:
    deck = catedra_hub.decks.get(payload.deck_id)
    if not deck:
        raise HTTPException(status_code=404, detail="Presentación no encontrada")

    # If user picked a .qmd file, check if compiled HTML exists or render it with Quarto!
    if deck["kind"] == "qmd":
        qmd_path = Path(deck["path"])
        html_path = qmd_path.with_suffix(".html")
        if not html_path.exists():
            if not QUARTO_BIN.exists():
                raise HTTPException(status_code=400, detail="Quarto no encontrado para compilar el .qmd")
            proc = await asyncio.create_subprocess_exec(
                str(QUARTO_BIN),
                "render",
                str(qmd_path),
                cwd=str(qmd_path.parent),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err_b = await asyncio.wait_for(proc.communicate(), timeout=120.0)
            if proc.returncode != 0 or not html_path.exists():
                raise HTTPException(
                    status_code=500,
                    detail=f"Error compilando Quarto: {err_b.decode('utf-8', errors='replace')[:300]}",
                )
        catedra_hub.scan_presentations()
        compiled = next((d for d in catedra_hub.decks.values() if d.get("path") == str(html_path)), None)
        if not compiled:
            raise HTTPException(status_code=500, detail="No se encontró el HTML compilado")
        deck = compiled

    catedra_hub.active_deck_id = deck["id"]
    catedra_hub.slide_state["deck_id"] = deck["id"]
    await catedra_hub.send_to_projectors({"type": "load_deck", "deck": deck})
    return {"ok": True, "deck": deck}


@app.post("/api/catedra/open-projector", dependencies=[Depends(require_admin)])
async def api_open_projector() -> dict[str, Any]:
    xdg = shutil.which("xdg-open")
    if not xdg:
        raise HTTPException(status_code=500, detail="xdg-open no disponible")
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    subprocess.Popen([xdg, f"http://127.0.0.1:{PORT}/projector"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True}


@app.post("/api/mirror/open", dependencies=[Depends(require_admin)])
async def api_mirror_open() -> dict[str, Any]:
    launcher = (Path.home() / "iphone-mirror/launch-desktop.sh")
    if not launcher.exists():
        raise HTTPException(status_code=404, detail="iPhone Mirroring no instalado")
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    subprocess.Popen([str(launcher)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True}


@app.post("/api/mirror/stop", dependencies=[Depends(require_admin)])
async def api_mirror_stop() -> dict[str, Any]:
    stopper = (Path.home() / "iphone-mirror/stop.sh")
    if stopper.exists():
        subprocess.Popen([str(stopper)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True}


@app.get("/deck/{deck_id}/{rel_path:path}")
async def serve_deck_asset(deck_id: str, rel_path: str, request: Request) -> FileResponse:
    # Allow projector on localhost or authenticated admin
    cookie_tok = request.cookies.get("herdr_token")
    if not (is_local_request(request) or check_token_value(cookie_tok)):
        raise HTTPException(status_code=401, detail="No autorizado")
    deck = catedra_hub.decks.get(deck_id)
    if not deck or deck.get("kind") != "html" or not deck.get("dir"):
        raise HTTPException(status_code=404, detail="Deck no disponible")
    base_dir = Path(deck["dir"]).resolve()
    target = (base_dir / rel_path).resolve()
    if not str(target).startswith(str(base_dir)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    return FileResponse(target)


# --- Classroom Live QR Polls ---
@app.post("/api/catedra/poll/start", dependencies=[Depends(require_admin)])
async def api_poll_start(payload: PollStartPayload) -> dict[str, Any]:
    opts = [o.strip() for o in payload.options if o.strip()]
    if len(opts) < 2:
        raise HTTPException(status_code=400, detail="Se requieren al menos 2 opciones")
    catedra_hub.poll_voters.clear()
    catedra_hub.poll = {
        "id": uuid.uuid4().hex[:8],
        "question": payload.question.strip(),
        "options": opts,
        "counts": [0] * len(opts),
        "active": True,
        "started_at": time.time(),
    }
    pub = catedra_hub.poll_public_dict()
    await catedra_hub.broadcast_all({"type": "poll_update", "poll": pub})
    return {"ok": True, "poll": pub}


@app.post("/api/catedra/poll/stop", dependencies=[Depends(require_admin)])
async def api_poll_stop() -> dict[str, Any]:
    catedra_hub.poll = None
    catedra_hub.poll_voters.clear()
    await catedra_hub.broadcast_all({"type": "poll_update", "poll": None})
    return {"ok": True}


@app.get("/api/poll/current")
async def api_poll_current() -> dict[str, Any]:
    if not catedra_hub.poll:
        return {"active": False, "poll": None}
    return {
        "active": True,
        "poll": {
            "id": catedra_hub.poll["id"],
            "question": catedra_hub.poll["question"],
            "options": catedra_hub.poll["options"],
        },
    }


@app.post("/api/poll/vote")
async def api_poll_vote(payload: VotePayload, request: Request) -> dict[str, Any]:
    if not catedra_hub.poll or not catedra_hub.poll.get("active"):
        raise HTTPException(status_code=400, detail="No hay ninguna encuesta activa en este momento.")
    idx = payload.option_index
    if idx < 0 or idx >= len(catedra_hub.poll["options"]):
        raise HTTPException(status_code=400, detail="Opción inválida")
    voter_key = f"{catedra_hub.poll['id']}:{payload.voter_id or (request.client.host if request.client else 'anon')}"
    if voter_key in catedra_hub.poll_voters:
        raise HTTPException(status_code=409, detail="Ya registraste tu respuesta en esta pregunta.")
    catedra_hub.poll_voters.add(voter_key)
    catedra_hub.poll["counts"][idx] += 1
    pub = catedra_hub.poll_public_dict()
    await catedra_hub.broadcast_all({"type": "poll_update", "poll": pub})
    return {"ok": True}


# --- WebSockets ---
@app.websocket("/ws/admin")
async def ws_admin(ws: WebSocket, token: Optional[str] = Query(default=None)) -> None:
    cookie_tok = ws.cookies.get("herdr_token")
    if not (check_token_value(token) or check_token_value(cookie_tok)):
        await ws.close(code=4401)
        return
    await ws.accept()
    admin_hub.clients.add(ws)
    try:
        if admin_hub.last_terminals:
            await ws.send_json({"type": "terminals", "terminals": admin_hub.last_terminals})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        admin_hub.clients.discard(ws)


@app.websocket("/ws/catedra")
async def ws_catedra(
    ws: WebSocket,
    role: Literal["remote", "projector"] = Query(default="remote"),
    token: Optional[str] = Query(default=None),
) -> None:
    client_host = (ws.client.host if ws.client else "") or ""
    cookie_tok = ws.cookies.get("herdr_token")
    is_local = client_host in ("127.0.0.1", "::1", "localhost")
    if role == "remote" and not (check_token_value(token) or check_token_value(cookie_tok)):
        await ws.close(code=4401)
        return
    if role == "projector" and not (is_local or check_token_value(token) or check_token_value(cookie_tok)):
        await ws.close(code=4401)
        return

    await ws.accept()
    group = catedra_hub.projectors if role == "projector" else catedra_hub.remotes
    group.add(ws)
    await catedra_hub.send_to_remotes({"type": "projector_count", "count": len(catedra_hub.projectors)})

    try:
        deck = catedra_hub.decks.get(catedra_hub.active_deck_id) or catedra_hub.decks.get("__demo__")
        await ws.send_json(
            {
                "type": "init",
                "deck": deck,
                "slide_state": catedra_hub.slide_state,
                "poll": catedra_hub.poll_public_dict(),
                "projectors_connected": len(catedra_hub.projectors),
            }
        )
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")
            if role == "remote":
                if mtype in ("cmd", "laser"):
                    await catedra_hub.send_to_projectors(msg)
            elif role == "projector":
                if mtype == "slide_state":
                    catedra_hub.slide_state.update(msg.get("state") or {})
                    await catedra_hub.send_to_remotes({"type": "slide_state", "state": catedra_hub.slide_state})
    except WebSocketDisconnect:
        pass
    finally:
        group.discard(ws)
        await catedra_hub.send_to_remotes({"type": "projector_count", "count": len(catedra_hub.projectors)})


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
