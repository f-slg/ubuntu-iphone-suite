#!/usr/bin/env python3
"""
Local web server (v4) for interactive 3D video-game-style GPS location simulation on iOS
using pymobiledevice3's no-root userspace RSD tunnel (USB & Wi-Fi).

v4 Additions:
- Active 7s GPS Heartbeat Keep-Alive to prevent iOS RemotePairing Wi-Fi MAX_IDLE_TIMEOUT drops when parked
- True transport liveness detection (_transport_watcher & rsd handle inspection)
- Live DVT roundtrip latency telemetry (latency_ms)
- Persistent human macro/ghost recordings (/api/recordings)
- Optional native Ubuntu desktop notifications (notify-send)
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import shutil
import subprocess
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal, Optional

import requests
from requests.adapters import HTTPAdapter
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from pymobiledevice3.exceptions import RemotePairingCompletedError
from pymobiledevice3.lockdown import create_using_tcp, create_using_usbmux, get_mobdev2_lockdowns
from pymobiledevice3.remote import tunnel_service
from pymobiledevice3.remote.userspace_tunnel import TunnelProvider, UserspaceRsdTunnel
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation
from pymobiledevice3.services.mobile_image_mounter import auto_mount

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ios-gps-map")

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "data.json"
ICON_FILE = BASE_DIR / "icon.svg"
DEFAULT_LAT = -0.002222
DEFAULT_LON = -78.455833
HEARTBEAT_INTERVAL_SEC = 7.0
HTTP_HEADERS = {"User-Agent": "ios-gps-map-local/4.0 (local personal tool)"}

http_session = requests.Session()
http_session.headers.update(HTTP_HEADERS)
_adapter = HTTPAdapter(pool_connections=12, pool_maxsize=24)
http_session.mount("https://", _adapter)
http_session.mount("http://", _adapter)

DEFAULT_FAVORITES = [
    {"id": "preset-mitad", "name": "🌎 Mitad del Mundo", "lat": -0.002222, "lon": -78.455833},
    {"id": "preset-carolina", "name": "🌳 Parque La Carolina", "lat": -0.180653, "lon": -78.467834},
    {"id": "preset-centro", "name": "🏛️ Centro Histórico", "lat": -0.220164, "lon": -78.512327},
    {"id": "preset-uio", "name": "✈️ Aeropuerto UIO", "lat": -0.129167, "lon": -78.357500},
]

POI_CATEGORY_TERMS: dict[str, str] = {
    "restaurant": "restaurant",
    "cafe": "cafe",
    "park": "park",
    "fuel": "fuel",
    "hospital": "hospital",
    "supermarket": "supermarket",
}

INTERSECTION_RE = re.compile(
    r"^\s*(.+?)\s+(?:y|e|&|/|esq\.?|esquina(?:\s+con)?|con)\s+(.+?)\s*$",
    re.IGNORECASE,
)

MODIFIER_ES = {
    "left": "a la izquierda",
    "slight left": "ligeramente a la izquierda",
    "sharp left": "cerrado a la izquierda",
    "right": "a la derecha",
    "slight right": "ligeramente a la derecha",
    "sharp right": "cerrado a la derecha",
    "straight": "recto",
    "uturn": "en U",
}


class LocationPayload(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)


class ConnectPayload(BaseModel):
    mode: Literal["usb", "wifi"] = "usb"
    wifi_host: Optional[str] = None


class RouteRequest(BaseModel):
    profile: Literal["car", "bike", "foot", "direct"] = "car"
    points: list[tuple[float, float]] = Field(..., min_length=2)
    alternatives: bool = True


class FavoriteCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)


class SavedRouteCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    profile: Literal["car", "bike", "foot", "direct"] = "car"
    waypoints: list[tuple[float, float]] = Field(..., min_length=2)
    coordinates: list[tuple[float, float]] = Field(..., min_length=2)
    distance_m: float = 0.0


class RecordingCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    duration_s: float = Field(..., gt=0.0)
    distance_m: float = Field(default=0.0, ge=0.0)
    # Each frame: [t_sec, lat, lon, heading, speed_kmh]
    frames: list[list[float]] = Field(..., min_length=2, max_length=30000)


class NotifyPayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    body: str = Field(default="", max_length=200)


class ItineraryStop(BaseModel):
    id: str = Field(default_factory=lambda: f"stop-{uuid.uuid4().hex[:6]}")
    name: str = Field(..., min_length=1, max_length=80)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    wait_seconds: int = Field(default=60, ge=0, le=86400)
    profile: Literal["car", "bike", "foot", "direct"] = "car"
    speed_kmh: float = Field(default=45.0, ge=1.0, le=220.0)


class ItineraryPayload(BaseModel):
    stops: list[ItineraryStop] = Field(default_factory=list)
    loop: bool = False


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def send_desktop_notification(title: str, body: str) -> bool:
    notify_bin = shutil.which("notify-send")
    if not notify_bin:
        return False
    cmd = [notify_bin, "--app-name=iOS GPS Map 3D"]
    if ICON_FILE.exists():
        cmd.extend(["-i", str(ICON_FILE)])
    cmd.extend([title, body])
    with suppress(Exception):
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    return False


def load_store() -> dict[str, Any]:
    default_session = {
        "lat": DEFAULT_LAT,
        "lon": DEFAULT_LON,
        "mode": "usb",
        "wifi_host": "",
        "wifi_ready": False,
        "device": {},
    }
    if not DATA_FILE.exists():
        data = {
            "favorites": list(DEFAULT_FAVORITES),
            "routes": [],
            "recordings": [],
            "itinerary": {"stops": [], "loop": False},
            "session": default_session,
        }
        save_store(data)
        return data
    try:
        raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Invalid store format")
        raw.setdefault("favorites", list(DEFAULT_FAVORITES))
        raw.setdefault("routes", [])
        raw.setdefault("recordings", [])
        raw.setdefault("itinerary", {"stops": [], "loop": False})
        raw.setdefault("session", default_session)
        return raw
    except Exception:
        logger.warning("Corrupt data.json, recreating defaults")
        data = {
            "favorites": list(DEFAULT_FAVORITES),
            "routes": [],
            "recordings": [],
            "itinerary": {"stops": [], "loop": False},
            "session": default_session,
        }
        save_store(data)
        return data


def save_store(data: dict[str, Any]) -> None:
    tmp = DATA_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DATA_FILE)


async def _open_wifi_mobdev2_provider(wifi_host: Optional[str], udid: Optional[str]) -> TunnelProvider:
    lockdown = None
    if wifi_host:
        host = wifi_host.strip().split(":")[0]
        lockdown = await create_using_tcp(hostname=host, autopair=False)
    else:
        gen = get_mobdev2_lockdowns(udid=udid)
        try:
            async for _, ld in gen:
                lockdown = ld
                break
        finally:
            await gen.aclose()
    if lockdown is None:
        raise RuntimeError(
            "No se encontró el iPhone en la red Wi-Fi. Verifica que esté activo en la misma Wi-Fi o ingresa su IP."
        )
    try:
        svc = await tunnel_service.CoreDeviceTunnelProxy.create(lockdown)
        return TunnelProvider(svc, lockdown)
    except Exception:
        await lockdown.close()
        raise


class GPSController:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._tunnel: Optional[UserspaceRsdTunnel] = None
        self._rsd: Any = None
        self._dvt: Optional[DvtProvider] = None
        self._loc: Optional[LocationSimulation] = None

        self.mode: Literal["usb", "wifi"] = "usb"
        self.wifi_host: Optional[str] = None
        self.wifi_ready: bool = False
        self.connected: bool = False
        self.reconnecting: bool = False
        self.simulating: bool = False
        self.want_simulating: bool = True
        self.lat: float = DEFAULT_LAT
        self.lon: float = DEFAULT_LON
        self.latency_ms: Optional[float] = None
        self.device_info: dict[str, Any] = {}
        self.last_error: Optional[str] = None
        self._clients: set[WebSocket] = set()

        self._pending_coords: Optional[tuple[float, float]] = None
        self._coord_event = asyncio.Event()
        self._sender_task: Optional[asyncio.Task[None]] = None
        self._heartbeat_task: Optional[asyncio.Task[None]] = None
        self._stopping = False
        self._last_persist_at = 0.0
        self._last_set_mono = 0.0
        self._last_ping_push_mono = 0.0

    def _is_tunnel_alive(self) -> bool:
        """Inspect actual underlying UserspaceRsdTunnel transport state."""
        if not self.connected or self._loc is None or self._tunnel is None:
            return False
        if getattr(self._tunnel, "rsd", None) is None:
            return False
        watcher = getattr(self._tunnel, "_transport_watcher", None)
        if watcher is not None and watcher.done():
            return False
        return True

    def load_saved_session(self) -> None:
        store = load_store()
        sess = store.get("session") or {}
        self.lat = float(sess.get("lat", DEFAULT_LAT))
        self.lon = float(sess.get("lon", DEFAULT_LON))
        saved_mode = sess.get("mode", "usb")
        self.mode = saved_mode if saved_mode in ("usb", "wifi") else "usb"
        self.wifi_host = (sess.get("wifi_host") or "").strip() or None
        self.wifi_ready = bool(sess.get("wifi_ready", False))
        if isinstance(sess.get("device"), dict):
            self.device_info = dict(sess["device"])

    def persist_session(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_persist_at) < 8.0:
            return
        self._last_persist_at = now
        try:
            store = load_store()
            store["session"] = {
                "lat": round(self.lat, 7),
                "lon": round(self.lon, 7),
                "mode": self.mode,
                "wifi_host": self.wifi_host or "",
                "wifi_ready": self.wifi_ready,
                "device": self.device_info,
            }
            save_store(store)
        except Exception as exc:
            logger.debug("persist_session skipped: %s", exc)

    def start_background_workers(self) -> None:
        self._stopping = False
        if self._sender_task is None or self._sender_task.done():
            self._sender_task = asyncio.create_task(self._sender_loop(), name="gps-coalescing-sender")
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name="gps-keepalive-heartbeat")

    async def stop_background_workers(self) -> None:
        self._stopping = True
        self._coord_event.set()
        for task in (self._sender_task, self._heartbeat_task):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
        self.persist_session(force=True)

    def status_dict(self) -> dict[str, Any]:
        alive = self._is_tunnel_alive()
        return {
            "type": "status",
            "mode": self.mode,
            "wifi_host": self.wifi_host or "",
            "wifi_ready": self.wifi_ready,
            "connected": alive,
            "reconnecting": self.reconnecting,
            "simulating": self.simulating and alive,
            "lat": self.lat,
            "lon": self.lon,
            "latency_ms": self.latency_ms if alive else None,
            "device": self.device_info,
            "error": self.last_error,
        }

    async def broadcast(self, payload: Optional[dict[str, Any]] = None) -> None:
        msg = payload or self.status_dict()
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    def enqueue_location(self, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self.want_simulating = True
        self._pending_coords = (lat, lon)
        self._coord_event.set()

    async def _send_dvt_coords_unlocked(self, lat: float, lon: float) -> None:
        assert self._loc is not None
        t0 = time.perf_counter()
        await self._loc.set(lat, lon)
        self.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        self._last_set_mono = time.monotonic()
        self.simulating = True
        self.last_error = None

    async def _sender_loop(self) -> None:
        while not self._stopping:
            await self._coord_event.wait()
            self._coord_event.clear()
            if self._stopping:
                break

            coords = self._pending_coords
            self._pending_coords = None
            if coords is None:
                continue

            lat, lon = coords
            prev_sim = self.simulating
            prev_conn = self._is_tunnel_alive()
            need_reconnect = False

            async with self._lock:
                if not self._is_tunnel_alive():
                    await self._disconnect_unlocked(clear_first=False)
                    need_reconnect = True
                else:
                    try:
                        await self._send_dvt_coords_unlocked(lat, lon)
                        self.persist_session(force=False)
                    except Exception as exc:
                        logger.warning("DVT channel dropped during set (%s); triggering auto-reconnect...", exc)
                        self.last_error = f"{type(exc).__name__}: {exc}"
                        await self._disconnect_unlocked(clear_first=False)
                        need_reconnect = True

            if need_reconnect and not self._stopping and self.want_simulating:
                self.reconnecting = True
                await self.broadcast()
                st = await self.connect(initial_set=True)
                self.reconnecting = False
                if st["connected"]:
                    logger.info("Auto-reconnect succeeded (%s)!", self.mode.upper())
                await self.broadcast()
            elif self.simulating != prev_sim or self._is_tunnel_alive() != prev_conn:
                await self.broadcast()
            else:
                now = time.monotonic()
                if (now - self._last_ping_push_mono) >= 2.5:
                    self._last_ping_push_mono = now
                    await self.broadcast({"type": "ping", "latency_ms": self.latency_ms})

    async def _heartbeat_loop(self) -> None:
        """
        1) Sends an active GPS keep-alive every 7s while parked so RemotePairing Wi-Fi
           never hits its ~17-30s MAX_IDLE_TIMEOUT and reverts Find My to real GPS.
        2) Immediately detects silent transport teardown and triggers auto-reconnect.
        """
        while not self._stopping:
            await asyncio.sleep(HEARTBEAT_INTERVAL_SEC)
            if self._stopping:
                break
            if self._lock.locked():
                continue

            need_reconnect = False
            did_keepalive = False

            async with self._lock:
                alive = self._is_tunnel_alive()
                if self.connected and not alive:
                    logger.warning("Heartbeat detected closed transport; tearing down stale handles...")
                    await self._disconnect_unlocked(clear_first=False)
                    need_reconnect = self.want_simulating
                elif not alive:
                    need_reconnect = self.want_simulating
                elif self.want_simulating and self.simulating:
                    idle_for = time.monotonic() - self._last_set_mono
                    if idle_for >= (HEARTBEAT_INTERVAL_SEC - 0.8):
                        try:
                            await self._send_dvt_coords_unlocked(self.lat, self.lon)
                            did_keepalive = True
                        except Exception as exc:
                            logger.warning("Heartbeat keep-alive failed (%s); reconnecting...", exc)
                            self.last_error = f"{type(exc).__name__}: {exc}"
                            await self._disconnect_unlocked(clear_first=False)
                            need_reconnect = True

            if need_reconnect and not self._stopping:
                self.reconnecting = True
                await self.broadcast()
                await self.connect(initial_set=True)
                self.reconnecting = False
                await self.broadcast()
            elif did_keepalive:
                await self.broadcast({"type": "ping", "latency_ms": self.latency_ms})

    async def prepare_wifi_over_usb(self) -> dict[str, Any]:
        async with self._lock:
            lockdown = await create_using_usbmux(autopair=True)
            try:
                udid = lockdown.udid
                await lockdown.set_enable_wifi_connections(True)
                wifi_enabled = await lockdown.get_enable_wifi_connections()

                rp_paired = False
                try:
                    rp_service = await tunnel_service.RemotePairingLockdownService.create(lockdown)
                    try:
                        try:
                            await rp_service.connect(autopair=True)
                        except RemotePairingCompletedError:
                            await rp_service.close()
                            rp_service = await tunnel_service.RemotePairingLockdownService.create(lockdown)
                            await rp_service.connect(autopair=False)
                        rp_paired = True
                    finally:
                        await rp_service.close()
                except Exception as rp_err:
                    logger.warning("RemotePairing over lockdown note: %s", rp_err)

                self.wifi_ready = bool(wifi_enabled or rp_paired)
                if udid:
                    self.device_info.setdefault("udid", udid)
                self.persist_session(force=True)
                return {
                    "ok": True,
                    "udid": udid,
                    "wifi_connections": wifi_enabled,
                    "remotepairing_paired": rp_paired,
                }
            finally:
                await lockdown.close()

    async def connect(
        self,
        initial_set: bool = True,
        mode: Optional[Literal["usb", "wifi"]] = None,
        wifi_host: Optional[str] = None,
        allow_fallback: bool = False,
    ) -> dict[str, Any]:
        async with self._lock:
            if mode is not None:
                self.mode = mode
            if wifi_host is not None:
                self.wifi_host = wifi_host.strip() or None

            await self._disconnect_unlocked(clear_first=False)
            self.last_error = None
            known_udid = self.device_info.get("udid") or None

            modes_to_try: list[Literal["usb", "wifi"]] = [self.mode]
            if allow_fallback:
                alt: Literal["usb", "wifi"] = "wifi" if self.mode == "usb" else "usb"
                if alt == "usb" or self.wifi_ready or known_udid:
                    modes_to_try.append(alt)

            last_exc: Optional[Exception] = None
            for try_mode in modes_to_try:
                try:
                    if try_mode == "usb":
                        logger.info("Opening no-root userspace RSD tunnel over USB...")
                        tunnel = UserspaceRsdTunnel(autopair=True, remotepairing_fallback=False)
                        rsd = await tunnel.aopen()
                    else:
                        logger.info("Opening no-root userspace RSD tunnel over Wi-Fi (host=%s)...", self.wifi_host)
                        rp_addr: Optional[tuple[str, int]] = None
                        if self.wifi_host:
                            host_part, _, port_part = self.wifi_host.partition(":")
                            rp_addr = (host_part.strip(), int(port_part) if port_part.isdigit() else 49152)
                        try:
                            tunnel = UserspaceRsdTunnel(
                                serial=known_udid,
                                remotepairing=True,
                                remotepairing_address=rp_addr,
                            )
                            rsd = await tunnel.aopen()
                        except Exception as rp_exc:
                            logger.warning("RemotePairing Wi-Fi attempt failed (%s); trying mobdev2 Wi-Fi...", rp_exc)
                            tunnel = UserspaceRsdTunnel(
                                provider_factory=lambda: _open_wifi_mobdev2_provider(self.wifi_host, known_udid)
                            )
                            rsd = await tunnel.aopen()

                    self.mode = try_mode
                    self._tunnel = tunnel
                    self._rsd = rsd

                    all_vals = getattr(rsd, "all_values", {}) or {}
                    self.device_info = {
                        "name": all_vals.get("DeviceName", self.device_info.get("name", "iPhone")),
                        "product_type": all_vals.get(
                            "ProductType", getattr(rsd, "product_type", self.device_info.get("product_type", ""))
                        ),
                        "ios_version": all_vals.get(
                            "ProductVersion", getattr(rsd, "product_version", self.device_info.get("ios_version", ""))
                        ),
                        "udid": getattr(rsd, "udid", "") or known_udid or "",
                    }

                    logger.info(
                        "Connected (%s) to %s (%s, iOS %s). Verifying DeveloperDiskImage...",
                        self.mode.upper(),
                        self.device_info["name"],
                        self.device_info["product_type"],
                        self.device_info["ios_version"],
                    )
                    try:
                        await auto_mount(rsd)
                    except Exception as mount_err:
                        logger.warning("auto_mount note: %s", mount_err)

                    dvt = DvtProvider(rsd)
                    await dvt.__aenter__()
                    self._dvt = dvt

                    loc = LocationSimulation(dvt)
                    await loc.__aenter__()
                    self._loc = loc
                    self.connected = True
                    self.last_error = None

                    if initial_set and self.want_simulating:
                        target_lat, target_lon = self._pending_coords or (self.lat, self.lon)
                        await self._send_dvt_coords_unlocked(target_lat, target_lon)
                        self.lat, self.lon = target_lat, target_lon
                        logger.info(
                            "GPS active at %.6f, %.6f (%s, %.1f ms)",
                            self.lat,
                            self.lon,
                            self.mode.upper(),
                            self.latency_ms or 0.0,
                        )

                    self.persist_session(force=True)
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Connect attempt (%s) failed: %s", try_mode, exc)
                    await self._disconnect_unlocked(clear_first=False)

            if last_exc is not None:
                self.last_error = f"{type(last_exc).__name__}: {last_exc}"

        await self.broadcast()
        return self.status_dict()

    async def _disconnect_unlocked(self, clear_first: bool = False) -> None:
        if clear_first and self._loc is not None and self.connected:
            with suppress(Exception):
                await self._loc.clear()
        if self._loc is not None:
            with suppress(Exception):
                await self._loc.__aexit__(None, None, None)
            self._loc = None
        if self._dvt is not None:
            with suppress(Exception):
                await self._dvt.__aexit__(None, None, None)
            self._dvt = None
        if self._tunnel is not None:
            with suppress(Exception):
                await self._tunnel.aclose()
            self._tunnel = None
        self._rsd = None
        self.connected = False
        self.simulating = False
        self.latency_ms = None

    async def disconnect(self, clear_first: bool = False) -> None:
        async with self._lock:
            await self._disconnect_unlocked(clear_first=clear_first)
        await self.broadcast()

    async def set_location_sync(self, lat: float, lon: float) -> dict[str, Any]:
        self.enqueue_location(lat, lon)
        await asyncio.sleep(0.05)
        return self.status_dict()

    async def clear_location(self) -> dict[str, Any]:
        self.want_simulating = False
        self._pending_coords = None
        async with self._lock:
            if not self._is_tunnel_alive() or self._loc is None:
                raise RuntimeError("iPhone no conectado.")
            try:
                await self._loc.clear()
                self.simulating = False
                self.last_error = None
                logger.info("Simulated GPS cleared; real GPS restored.")
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                raise RuntimeError(self.last_error) from exc
        await self.broadcast()
        return self.status_dict()


controller = GPSController()
_reverse_cache: dict[tuple[int, int], tuple[float, dict[str, Any]]] = {}
_nearest_cache: dict[tuple[str, int, int], tuple[float, dict[str, Any]]] = {}


def _build_spanish_instruction(step: dict[str, Any]) -> tuple[str, str]:
    man = step.get("maneuver") or {}
    mtype = man.get("type", "turn")
    mod = man.get("modifier", "")
    name = (step.get("name") or "").strip()
    onto = f" hacia {name}" if name else ""
    dir_es = MODIFIER_ES.get(mod, "")

    icon = "⬆️"
    if "left" in mod:
        icon = "↰"
    elif "right" in mod:
        icon = "↱"
    elif mod == "uturn":
        icon = "↩️"

    if mtype == "depart":
        text = f"Inicia{onto}"
        icon = "🚩"
    elif mtype == "arrive":
        text = "Llegada al destino"
        icon = "🏁"
    elif mtype in ("roundabout", "rotary"):
        exit_num = man.get("exit")
        ex_str = f" (salida {exit_num})" if exit_num else ""
        text = f"Entra a la redondela{ex_str}{onto}"
        icon = "🔄"
    elif mtype == "merge":
        text = f"Incorpórate {dir_es}{onto}".strip()
    elif mtype == "fork":
        text = f"Toma la bifurcación {dir_es}{onto}".strip()
    elif mtype in ("new name", "continue"):
        text = f"Continúa {dir_es}{onto}".strip()
    else:
        text = f"Gira {dir_es}{onto}".strip() if dir_es else f"Sigue{onto}"
    return icon, text


def _parse_osrm_steps(legs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    steps_out: list[dict[str, Any]] = []
    for leg in legs:
        for st in leg.get("steps") or []:
            man = st.get("maneuver") or {}
            loc = man.get("location") or [0.0, 0.0]
            dist = float(st.get("distance") or 0.0)
            dur = float(st.get("duration") or 0.0)
            road_kmh = round(max(12.0, min(100.0, (dist / dur) * 3.6)), 1) if dur > 1.0 and dist > 5.0 else 35.0
            icon, instruction = _build_spanish_instruction(st)
            steps_out.append(
                {
                    "name": (st.get("name") or "").strip(),
                    "distance_m": dist,
                    "duration_s": dur,
                    "road_speed_kmh": road_kmh,
                    "maneuver_type": man.get("type", ""),
                    "modifier": man.get("modifier", ""),
                    "icon": icon,
                    "instruction": instruction,
                    "lat": float(loc[1]),
                    "lon": float(loc[0]),
                }
            )
    return steps_out


def _fetch_osrm_route(profile: str, points: list[tuple[float, float]], alternatives: bool = True) -> dict[str, Any]:
    coord_str = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
    profile_map = {
        "car": [
            f"https://routing.openstreetmap.de/routed-car/route/v1/driving/{coord_str}",
            f"https://router.project-osrm.org/route/v1/driving/{coord_str}",
        ],
        "bike": [
            f"https://routing.openstreetmap.de/routed-bike/route/v1/driving/{coord_str}",
        ],
        "foot": [
            f"https://routing.openstreetmap.de/routed-foot/route/v1/driving/{coord_str}",
        ],
    }
    urls = profile_map.get(profile, profile_map["car"])
    alt_param = "3" if (alternatives and len(points) == 2) else "false"
    params = {"overview": "full", "geometries": "geojson", "steps": "true", "alternatives": alt_param}
    last_err: Optional[Exception] = None

    for url in urls:
        try:
            resp = http_session.get(url, params=params, timeout=12)
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") == "Ok" and body.get("routes"):
                parsed_routes = []
                for idx, route in enumerate(body["routes"]):
                    coords = [[pt[1], pt[0]] for pt in route["geometry"]["coordinates"]]
                    legs = route.get("legs") or []
                    summary = " · ".join(leg.get("summary") for leg in legs if leg.get("summary")) or f"Opción {idx + 1}"
                    steps = _parse_osrm_steps(legs)
                    parsed_routes.append(
                        {
                            "index": idx,
                            "summary": summary,
                            "coordinates": coords,
                            "distance_m": float(route.get("distance", 0.0)),
                            "duration_s": float(route.get("duration", 0.0)),
                            "steps": steps,
                        }
                    )
                primary = parsed_routes[0]
                return {
                    "profile": profile,
                    "routes": parsed_routes,
                    "coordinates": primary["coordinates"],
                    "distance_m": primary["distance_m"],
                    "duration_s": primary["duration_s"],
                    "steps": primary["steps"],
                }
        except Exception as exc:
            last_err = exc
            logger.warning("OSRM routing failed on %s: %s", url, exc)

    raise RuntimeError(f"No se pudo calcular la ruta por calles ({last_err or 'sin resultados'})")


def _fetch_osrm_nearest(profile: str, lat: float, lon: float) -> dict[str, Any]:
    key = (profile, round(lat * 20000), round(lon * 20000))
    now = time.time()
    cached = _nearest_cache.get(key)
    if cached and (now - cached[0]) < 120:
        return cached[1]

    routed = {"car": "routed-car", "bike": "routed-bike", "foot": "routed-foot"}.get(profile, "routed-car")
    urls = [f"https://routing.openstreetmap.de/{routed}/nearest/v1/driving/{lon:.6f},{lat:.6f}"]
    if profile == "car":
        urls.append(f"https://router.project-osrm.org/nearest/v1/driving/{lon:.6f},{lat:.6f}")

    for url in urls:
        try:
            resp = http_session.get(url, params={"number": "1"}, timeout=4)
            resp.raise_for_status()
            body = resp.json()
            wps = body.get("waypoints") or []
            if body.get("code") == "Ok" and wps:
                wp = wps[0]
                snapped_lon, snapped_lat = wp["location"]
                res = {
                    "lat": float(snapped_lat),
                    "lon": float(snapped_lon),
                    "distance_m": float(wp.get("distance", 0.0)),
                    "name": wp.get("name") or "",
                }
                if len(_nearest_cache) > 1000:
                    _nearest_cache.clear()
                _nearest_cache[key] = (now, res)
                return res
        except Exception:
            pass

    return {"lat": lat, "lon": lon, "distance_m": 0.0, "name": ""}


def _query_highway_ways(street_name: str, viewbox: str) -> list[tuple[str, list[list[float]]]]:
    clean = street_name.strip(" ,.")
    if not clean:
        return []
    low = clean.lower()
    prefixes = [""] if low.startswith(("av", "calle ", "pasaje ", "autopista ")) else ["", "Avenida "]
    ways: list[tuple[str, list[list[float]]]] = []
    for pref in prefixes:
        try:
            resp = http_session.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "format": "jsonv2",
                    "street": pref + clean,
                    "polygon_geojson": "1",
                    "dedupe": "0",
                    "viewbox": viewbox,
                    "bounded": "1",
                    "limit": "40",
                    "accept-language": "es",
                },
                timeout=6,
            )
            resp.raise_for_status()
            for it in resp.json():
                if it.get("category") != "highway":
                    continue
                g = it.get("geojson") or {}
                lbl = it.get("name") or (pref + clean)
                if g.get("type") == "LineString":
                    ways.append((lbl, g["coordinates"]))
                elif g.get("type") == "MultiLineString":
                    for seg in g["coordinates"]:
                        ways.append((lbl, seg))
        except Exception as exc:
            logger.debug("Intersection way query note (%s): %s", pref + clean, exc)
    return ways


def _seg_intersection_or_closest(
    a1: list[float], a2: list[float], b1: list[float], b2: list[float], cos_lat: float
) -> tuple[float, float, float]:
    def to_xy(p: list[float]) -> tuple[float, float]:
        return ((p[0] - a1[0]) * 111320.0 * cos_lat, (p[1] - a1[1]) * 111320.0)

    x1, y1 = 0.0, 0.0
    x2, y2 = to_xy(a2)
    x3, y3 = to_xy(b1)
    x4, y4 = to_xy(b2)
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) > 1e-9:
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
        u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            ix = x1 + t * (x2 - x1)
            iy = y1 + t * (y2 - y1)
            return (0.0, a1[1] + iy / 111320.0, a1[0] + ix / (111320.0 * cos_lat))

    pts_a = [(x1, y1), (x2, y2), ((x1 + x2) * 0.5, (y1 + y2) * 0.5)]
    pts_b = [(x3, y3), (x4, y4), ((x3 + x4) * 0.5, (y3 + y4) * 0.5)]
    best_d = 1e18
    best_lat, best_lon = a1[1], a1[0]
    for ax, ay in pts_a:
        for bx, by in pts_b:
            d = math.hypot(ax - bx, ay - by)
            if d < best_d:
                best_d = d
                mx, my = (ax + bx) * 0.5, (ay + by) * 0.5
                best_lat = a1[1] + my / 111320.0
                best_lon = a1[0] + mx / (111320.0 * cos_lat)
    return (best_d, best_lat, best_lon)


def _solve_street_intersection(query: str, ref_lat: float, ref_lon: float) -> list[dict[str, Any]]:
    m = INTERSECTION_RE.match(query)
    if not m:
        return []
    street_a, street_b = m.group(1).strip(), m.group(2).strip()
    if "," in street_b:
        street_b = street_b.split(",")[0].strip()
    if len(street_a) < 3 or len(street_b) < 3:
        return []

    vb_city = f"{ref_lon - 0.18:.4f},{ref_lat + 0.18:.4f},{ref_lon + 0.18:.4f},{ref_lat - 0.18:.4f}"
    ways_a = _query_highway_ways(street_a, vb_city)
    ways_b = _query_highway_ways(street_b, vb_city)
    if not ways_a and not ways_b:
        return []

    if ways_a and (not ways_b or len(ways_a) <= len(ways_b)):
        lons = [p[0] for _, seg in ways_a for p in seg]
        lats = [p[1] for _, seg in ways_a for p in seg]
        vb_tight = f"{min(lons) - 0.013:.5f},{max(lats) + 0.013:.5f},{max(lons) + 0.013:.5f},{min(lats) - 0.013:.5f}"
        refined_b = _query_highway_ways(street_b, vb_tight)
        if refined_b:
            ways_b = refined_b
    elif ways_b:
        lons = [p[0] for _, seg in ways_b for p in seg]
        lats = [p[1] for _, seg in ways_b for p in seg]
        vb_tight = f"{min(lons) - 0.013:.5f},{max(lats) + 0.013:.5f},{max(lons) + 0.013:.5f},{min(lats) - 0.013:.5f}"
        refined_a = _query_highway_ways(street_a, vb_tight)
        if refined_a:
            ways_a = refined_a

    if not ways_a or not ways_b:
        return []

    cos_lat = max(0.05, math.cos(math.radians(ref_lat)))
    best = (1e18, 0.0, 0.0, "", "")
    for name_a, coords_a in ways_a:
        for name_b, coords_b in ways_b:
            for i in range(len(coords_a) - 1):
                for j in range(len(coords_b) - 1):
                    d, ilat, ilon = _seg_intersection_or_closest(
                        coords_a[i], coords_a[i + 1], coords_b[j], coords_b[j + 1], cos_lat
                    )
                    if d < best[0]:
                        best = (d, ilat, ilon, name_a, name_b)
                        if d == 0.0:
                            break

    if best[0] <= 65.0:
        return [
            {
                "display_name": f"📍 Esquina exacta: {best[3]} y {best[4]}",
                "lat": round(best[1], 7),
                "lon": round(best[2], 7),
                "is_intersection": True,
            }
        ]
    return []


_search_cache: dict[tuple[str, int, int], tuple[float, list[dict[str, Any]]]] = {}


def _format_photon_feature(feat: dict[str, Any]) -> str:
    props = feat.get("properties") or {}
    name = props.get("name") or ""
    street = props.get("street") or ""
    housenumber = props.get("housenumber") or ""
    district = props.get("district") or props.get("locality") or ""
    city = props.get("city") or props.get("county") or ""
    state = props.get("state") or ""
    country = props.get("country") or ""
    street_full = f"{street} {housenumber}".strip()
    parts = [p for p in [name, street_full if street_full != name else "", district, city, state, country] if p]
    deduped = list(dict.fromkeys(parts))
    return ", ".join(deduped) if deduped else "Ubicación en mapa"


def _fetch_search(query: str, ref_lat: Optional[float], ref_lon: Optional[float]) -> list[dict[str, Any]]:
    lat0 = ref_lat if ref_lat is not None else controller.lat
    lon0 = ref_lon if ref_lon is not None else controller.lon
    cache_key = (query.strip().lower(), round(lat0 * 50), round(lon0 * 50))
    now = time.time()
    cached = _search_cache.get(cache_key)
    if cached and (now - cached[0]) < 300:
        return cached[1]

    results: list[dict[str, Any]] = []
    if INTERSECTION_RE.match(query):
        with suppress(Exception):
            results.extend(_solve_street_intersection(query, lat0, lon0))

    # Primary: Photon (Komoot) OSM autocomplete geocoder (fast, proximity-ranked, no autocomplete block)
    photon_ok = False
    try:
        resp = http_session.get(
            "https://photon.komoot.io/api/",
            params={
                "q": query,
                "lat": f"{lat0:.5f}",
                "lon": f"{lon0:.5f}",
                "limit": "8",
            },
            timeout=6,
        )
        if resp.ok:
            feats = (resp.json() or {}).get("features") or []
            for feat in feats:
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                if len(coords) >= 2:
                    results.append(
                        {
                            "display_name": _format_photon_feature(feat),
                            "lat": float(coords[1]),
                            "lon": float(coords[0]),
                            "is_intersection": False,
                        }
                    )
            photon_ok = True
    except Exception as exc:
        logger.debug("Photon search fallback note: %s", exc)

    # Secondary fallback: Nominatim (only if Photon failed or returned nothing)
    if not photon_ok or not results:
        with suppress(Exception):
            viewbox = f"{lon0 - 0.22:.4f},{lat0 + 0.22:.4f},{lon0 + 0.22:.4f},{lat0 - 0.22:.4f}"
            nresp = http_session.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "format": "json",
                    "limit": 6,
                    "q": query,
                    "viewbox": viewbox,
                    "bounded": "0",
                    "accept-language": "es",
                },
                timeout=7,
            )
            if nresp.ok:
                for it in nresp.json():
                    results.append(
                        {
                            "display_name": it.get("display_name", ""),
                            "lat": float(it["lat"]),
                            "lon": float(it["lon"]),
                            "is_intersection": False,
                        }
                    )

    if len(_search_cache) > 400:
        _search_cache.clear()
    if results:
        _search_cache[cache_key] = (now, results)
    return results


def _fetch_pois(lat: float, lon: float, category: str, radius_m: float = 1800.0) -> list[dict[str, Any]]:
    term = POI_CATEGORY_TERMS.get(category, category)
    d_lat = radius_m / 111320.0
    cos_lat = max(0.05, math.cos(math.radians(lat)))
    d_lon = radius_m / (111320.0 * cos_lat)
    # Photon bbox: minLon,minLat,maxLon,maxLat
    bbox = f"{lon - d_lon:.6f},{lat - d_lat:.6f},{lon + d_lon:.6f},{lat + d_lat:.6f}"
    results: list[dict[str, Any]] = []

    try:
        presp = http_session.get(
            "https://photon.komoot.io/api/",
            params={"q": term, "lat": f"{lat:.5f}", "lon": f"{lon:.5f}", "bbox": bbox, "limit": "16"},
            timeout=7,
        )
        if presp.ok:
            for feat in (presp.json() or {}).get("features") or []:
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                if len(coords) >= 2:
                    ilat, ilon = float(coords[1]), float(coords[0])
                    disp = _format_photon_feature(feat)
                    short_name = (feat.get("properties") or {}).get("name") or disp.split(",")[0]
                    results.append(
                        {
                            "name": short_name,
                            "display_name": disp,
                            "lat": ilat,
                            "lon": ilon,
                            "distance_m": haversine_m(lat, lon, ilat, ilon),
                            "category": category,
                        }
                    )
    except Exception:
        pass

    if not results:
        with suppress(Exception):
            viewbox = f"{lon - d_lon:.6f},{lat + d_lat:.6f},{lon + d_lon:.6f},{lat - d_lat:.6f}"
            resp = http_session.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "format": "json",
                    "q": term,
                    "viewbox": viewbox,
                    "bounded": "1",
                    "limit": "14",
                    "accept-language": "es",
                },
                timeout=8,
            )
            if resp.ok:
                for it in resp.json():
                    ilat, ilon = float(it["lat"]), float(it["lon"])
                    disp = it.get("display_name", "")
                    results.append(
                        {
                            "name": it.get("name") or disp.split(",")[0],
                            "display_name": disp,
                            "lat": ilat,
                            "lon": ilon,
                            "distance_m": haversine_m(lat, lon, ilat, ilon),
                            "category": category,
                        }
                    )

    results.sort(key=lambda x: x["distance_m"])
    return results


def _fetch_reverse(lat: float, lon: float) -> dict[str, Any]:
    key = (round(lat * 3000), round(lon * 3000))
    now = time.time()
    cached = _reverse_cache.get(key)
    if cached and (now - cached[0]) < 600:
        return cached[1]

    result: Optional[dict[str, Any]] = None
    try:
        presp = http_session.get(
            "https://photon.komoot.io/reverse",
            params={"lat": f"{lat:.6f}", "lon": f"{lon:.6f}"},
            timeout=5,
        )
        if presp.ok:
            feats = (presp.json() or {}).get("features") or []
            if feats:
                props = feats[0].get("properties") or {}
                road = props.get("street") or props.get("name") or ""
                area = props.get("district") or props.get("locality") or ""
                city = props.get("city") or props.get("county") or ""
                parts = [p for p in [road, area, city] if p]
                label = ", ".join(dict.fromkeys(parts))
                if label:
                    result = {"label": label, "road": road, "city": city}
    except Exception:
        pass

    if result is None:
        with suppress(Exception):
            resp = http_session.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": 18, "accept-language": "es"},
                timeout=6,
            )
            if resp.ok:
                data = resp.json()
                addr = data.get("address") or {}
                road = addr.get("road") or addr.get("pedestrian") or addr.get("path") or addr.get("square") or ""
                area = addr.get("neighbourhood") or addr.get("suburb") or addr.get("city_district") or addr.get("town") or ""
                city = addr.get("city") or addr.get("municipality") or addr.get("state") or ""
                parts = [p for p in [road, area, city] if p]
                label = ", ".join(dict.fromkeys(parts)) if parts else (data.get("display_name") or "").split(",")[0]
                result = {"label": label or "Ubicación en mapa", "road": road, "city": city}

    if result is None:
        result = {"label": "Ubicación en mapa", "road": "", "city": ""}

    if len(_reverse_cache) > 600:
        _reverse_cache.clear()
    _reverse_cache[key] = (now, result)
    return result


@asynccontextmanager
async def lifespan(_app: FastAPI):
    controller.load_saved_session()
    controller.start_background_workers()
    await controller.connect(initial_set=True, allow_fallback=True)
    try:
        yield
    finally:
        logger.info("Shutting down server and closing iPhone session...")
        await controller.stop_background_workers()
        await controller.disconnect(clear_first=False)


app = FastAPI(title="iOS GPS Map Controller 3D v4.2", lifespan=lifespan)

HERDR_CFG_PATH = (Path.home() / "herdr-pocket/config.json")


def _get_mobile_creds() -> tuple[str, str]:
    if HERDR_CFG_PATH.exists():
        with suppress(Exception):
            d = json.loads(HERDR_CFG_PATH.read_text(encoding="utf-8"))
            return str(d.get("token", "")), str(d.get("pin", "000000"))
    return "", "000000"


def _is_valid_cred(val: Optional[str]) -> bool:
    if not val:
        return False
    tok, pin = _get_mobile_creds()
    v = val.strip()
    return (bool(tok) and v == tok) or (bool(pin) and v == pin)


@app.middleware("http")
async def mobile_pin_gate(request: Request, call_next):
    client_ip = (request.client.host if request.client else "") or ""
    path = request.url.path
    if client_ip in ("127.0.0.1", "::1", "localhost") or path in ("/apple-touch-icon.png", "/icon-512.png", "/manifest.json", "/api/mobile-login"):
        return await call_next(request)

    q_tok = request.query_params.get("token")
    if _is_valid_cred(q_tok):
        tok, _ = _get_mobile_creds()
        resp = RedirectResponse(url="/", status_code=302)
        resp.set_cookie("gps_token", tok or q_tok, max_age=86400 * 90, httponly=False, samesite="lax")
        return resp

    c_tok = request.cookies.get("gps_token") or request.cookies.get("herdr_token")
    if _is_valid_cred(c_tok):
        return await call_next(request)

    if path.startswith("/api/"):
        return JSONResponse({"detail": "PIN requerido"}, status_code=401)

    login_html = """<!doctype html><html lang="es"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=2">
    <title>GPS 3D Pocket</title>
    <style>body{margin:0;height:100dvh;display:flex;align-items:center;justify-content:center;background:#090d16;color:#f8fafc;font-family:-apple-system,system-ui,sans-serif;}
    .box{background:#111827;border:1px solid #1f2937;border-radius:20px;padding:24px;width:90%;max-width:320px;text-align:center;display:flex;flex-direction:column;gap:12px;}
    input{background:#050811;border:1px solid #334155;color:#fff;padding:12px;border-radius:12px;font-size:18px;text-align:center;letter-spacing:3px;}
    button{background:linear-gradient(135deg,#059669,#0284c7);border:none;color:#fff;font-weight:800;padding:12px;border-radius:12px;font-size:15px;}</style></head>
    <body><form class="box" method="post" action="/api/mobile-login">
      <div style="font-size:36px;">🕹️</div>
      <div style="font-size:18px;font-weight:800;">GPS 3D Pocket</div>
      <div style="font-size:12.5px;color:#94a3b8;">Ingresa tu PIN de 6 dígitos</div>
      <input name="pin" type="password" inputmode="numeric" placeholder="000000" required />
      <button type="submit">Entrar</button>
    </form></body></html>"""
    return HTMLResponse(login_html)


@app.post("/api/mobile-login")
async def api_mobile_login(request: Request):
    body = (await request.body()).decode("utf-8", errors="ignore")
    from urllib.parse import parse_qs
    pin = (parse_qs(body).get("pin") or [""])[0]
    if not _is_valid_cred(pin):
        return HTMLResponse("<script>alert('PIN incorrecto');location.href='/';</script>", status_code=401)
    tok, _ = _get_mobile_creds()
    resp = RedirectResponse(url="/", status_code=303)
    resp.set_cookie("gps_token", tok or pin, max_age=86400 * 90, httponly=False, samesite="lax")
    return resp


@app.get("/apple-touch-icon.png")
async def gps_touch_icon() -> FileResponse:
    return FileResponse(BASE_DIR / "icon-180.png", media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/icon-512.png")
async def gps_icon_512() -> FileResponse:
    return FileResponse(BASE_DIR / "icon-512.png", media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
async def gps_manifest() -> JSONResponse:
    return JSONResponse(
        {
            "name": "GPS 3D Pocket",
            "short_name": "GPS 3D",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0b1020",
            "theme_color": "#082f49",
            "icons": [
                {"src": "/apple-touch-icon.png?v=2", "sizes": "180x180", "type": "image/png"},
                {"src": "/icon-512.png?v=2", "sizes": "512x512", "type": "image/png"},
            ],
        }
    )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(
        BASE_DIR / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    return controller.status_dict()


@app.post("/api/location")
async def post_location(payload: LocationPayload) -> dict[str, Any]:
    return await controller.set_location_sync(payload.lat, payload.lon)


@app.post("/api/clear")
async def post_clear() -> dict[str, Any]:
    try:
        return await controller.clear_location()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/reconnect")
async def post_reconnect(payload: Optional[ConnectPayload] = Body(default=None)) -> dict[str, Any]:
    mode = payload.mode if payload else None
    wifi_host = payload.wifi_host if payload else None
    controller.want_simulating = True
    return await controller.connect(initial_set=True, mode=mode, wifi_host=wifi_host)


@app.post("/api/prepare-wifi")
async def post_prepare_wifi() -> dict[str, Any]:
    try:
        res = await controller.prepare_wifi_over_usb()
        await controller.broadcast()
        return res
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Conecta primero el iPhone por USB para habilitar Wi-Fi ({type(exc).__name__}: {exc})",
        ) from exc


@app.post("/api/notify")
async def post_notify(payload: NotifyPayload) -> dict[str, Any]:
    sent = send_desktop_notification(payload.title, payload.body)
    return {"ok": sent}


@app.post("/api/route")
async def post_route(req: RouteRequest) -> dict[str, Any]:
    if req.profile == "direct":
        coords = [[lat, lon] for lat, lon in req.points]
        dist = sum(
            haversine_m(coords[i][0], coords[i][1], coords[i + 1][0], coords[i + 1][1])
            for i in range(len(coords) - 1)
        )
        single = {
            "index": 0,
            "summary": "Línea recta",
            "coordinates": coords,
            "distance_m": dist,
            "duration_s": 0.0,
            "steps": [],
        }
        return {
            "profile": "direct",
            "routes": [single],
            "coordinates": coords,
            "distance_m": dist,
            "duration_s": 0.0,
            "steps": [],
        }
    try:
        return await asyncio.to_thread(_fetch_osrm_route, req.profile, req.points, req.alternatives)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/nearest")
async def api_nearest(
    profile: Literal["car", "bike", "foot"] = Query(default="car"),
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
) -> dict[str, Any]:
    return await asyncio.to_thread(_fetch_osrm_nearest, profile, lat, lon)


@app.get("/api/pois")
async def api_pois(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    category: str = Query(default="restaurant"),
    radius_m: float = Query(default=2000.0, ge=200.0, le=15000.0),
) -> list[dict[str, Any]]:
    try:
        return await asyncio.to_thread(_fetch_pois, lat, lon, category, radius_m)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error buscando POIs: {exc}") from exc


@app.get("/api/search")
async def api_search(
    q: str = Query(..., min_length=1, max_length=160),
    lat: Optional[float] = Query(default=None, ge=-90, le=90),
    lon: Optional[float] = Query(default=None, ge=-180, le=180),
) -> list[dict[str, Any]]:
    try:
        return await asyncio.to_thread(_fetch_search, q, lat, lon)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error buscando lugar: {exc}") from exc


@app.get("/api/reverse")
async def api_reverse(lat: float = Query(..., ge=-90, le=90), lon: float = Query(..., ge=-180, le=180)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_fetch_reverse, lat, lon)
    except Exception:
        return {"label": "", "road": "", "city": ""}


@app.get("/api/data")
async def get_data() -> dict[str, Any]:
    return load_store()


@app.post("/api/favorites")
async def add_favorite(fav: FavoriteCreate) -> dict[str, Any]:
    store = load_store()
    item = {
        "id": f"fav-{uuid.uuid4().hex[:8]}",
        "name": fav.name.strip(),
        "lat": fav.lat,
        "lon": fav.lon,
    }
    store["favorites"].append(item)
    save_store(store)
    return item


@app.delete("/api/favorites/{fav_id}")
async def delete_favorite(fav_id: str) -> dict[str, Any]:
    store = load_store()
    before = len(store["favorites"])
    store["favorites"] = [f for f in store["favorites"] if f.get("id") != fav_id]
    if len(store["favorites"]) == before:
        raise HTTPException(status_code=404, detail="Favorito no encontrado")
    save_store(store)
    return {"ok": True}


@app.post("/api/routes")
async def save_route(route: SavedRouteCreate) -> dict[str, Any]:
    store = load_store()
    item = {
        "id": f"route-{uuid.uuid4().hex[:8]}",
        "name": route.name.strip(),
        "profile": route.profile,
        "waypoints": route.waypoints,
        "coordinates": route.coordinates,
        "distance_m": route.distance_m,
    }
    store["routes"].append(item)
    save_store(store)
    return item


@app.delete("/api/routes/{route_id}")
async def delete_route(route_id: str) -> dict[str, Any]:
    store = load_store()
    before = len(store["routes"])
    store["routes"] = [r for r in store["routes"] if r.get("id") != route_id]
    if len(store["routes"]) == before:
        raise HTTPException(status_code=404, detail="Ruta no encontrada")
    save_store(store)
    return {"ok": True}


@app.post("/api/recordings")
async def save_recording(rec: RecordingCreate) -> dict[str, Any]:
    store = load_store()
    item = {
        "id": f"rec-{uuid.uuid4().hex[:8]}",
        "name": rec.name.strip(),
        "duration_s": round(rec.duration_s, 1),
        "distance_m": round(rec.distance_m, 1),
        "frames": rec.frames,
    }
    store.setdefault("recordings", []).append(item)
    save_store(store)
    return {"id": item["id"], "name": item["name"], "duration_s": item["duration_s"], "distance_m": item["distance_m"]}


@app.delete("/api/recordings/{rec_id}")
async def delete_recording(rec_id: str) -> dict[str, Any]:
    store = load_store()
    recs = store.setdefault("recordings", [])
    before = len(recs)
    store["recordings"] = [r for r in recs if r.get("id") != rec_id]
    if len(store["recordings"]) == before:
        raise HTTPException(status_code=404, detail="Grabación no encontrada")
    save_store(store)
    return {"ok": True}


@app.put("/api/itinerary")
async def put_itinerary(payload: ItineraryPayload) -> dict[str, Any]:
    store = load_store()
    itin = payload.model_dump()
    store["itinerary"] = itin
    save_store(store)
    return itin


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    client_ip = (ws.client.host if ws.client else "") or ""
    c_tok = ws.cookies.get("gps_token") or ws.cookies.get("herdr_token") or ws.query_params.get("token")
    if client_ip not in ("127.0.0.1", "::1", "localhost") and not _is_valid_cred(c_tok):
        await ws.close(code=4401)
        return
    await ws.accept()
    controller._clients.add(ws)
    try:
        await ws.send_json(controller.status_dict())
        while True:
            msg = await ws.receive_json()
            action = msg.get("action")
            if action == "set":
                lat = float(msg["lat"])
                lon = float(msg["lon"])
                if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                    await ws.send_json({"type": "error", "error": "Coordenadas fuera de rango"})
                    continue
                controller.enqueue_location(lat, lon)
            elif action == "clear":
                try:
                    await controller.clear_location()
                except RuntimeError as exc:
                    await ws.send_json({"type": "error", "error": str(exc)})
            elif action == "reconnect":
                req_mode = msg.get("mode")
                req_host = msg.get("wifi_host")
                controller.want_simulating = True
                await controller.connect(
                    initial_set=True,
                    mode=req_mode if req_mode in ("usb", "wifi") else None,
                    wifi_host=req_host,
                )
    except WebSocketDisconnect:
        pass
    finally:
        controller._clients.discard(ws)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8765, log_level="info")
