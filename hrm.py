#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BLE HRM – modern dashboard (PySide6 + bleak) — STABIL "TRADITIONELL" RECONNECT

Den här versionen är designad för macOS + Polar/Verity/H10 där "tystnad" / ur räckvidd ofta innebär att
bleak tappar kopplingen och att direkt reconnect på samma identifier ibland misslyckas.

Viktiga val i denna fil:
- INGEN macOS PyObjC/CoreBluetooth-RSSI (helt borttaget)
- INGEN advertising-RSSI watcher (helt borttaget)
- RECONNECT är "klassisk":
    connect -> start_notify -> loop medan ansluten -> vid disconnect/exception: stäng -> backoff -> RESCAN vid behov -> connect igen
- Vid fel "Device with address ... was not found" görs en scan och device_id uppdateras om en match hittas.

Krav:
  python -m pip install --upgrade PySide6 bleak

Tips macOS:
- Systeminställningar → Integritet & säkerhet → Bluetooth → ge Terminal/iTerm behörighet.
- Stäng Polar Flow (den kan hålla lås på sensorn).
- Se till att sensorn är i BLE-läge (blinkar blått).

DEBUG:
  DEBUG_BLE=1 python ble_hrm_dashboard.py
"""

from __future__ import annotations
import sys, os, time, csv, math, random, threading, asyncio, contextlib, platform
from pathlib import Path
from typing import Dict, Optional, Tuple, List, Deque
from collections import deque

from PySide6 import QtCore, QtGui, QtWidgets

DEBUG = os.getenv("DEBUG_BLE", "") not in ("", "0", "false", "False")
def dprint(*a):
    if DEBUG:
        print(*a, file=sys.stderr)


# -------------------- bleak --------------------
try:
    from bleak import BleakScanner, BleakClient
except Exception:
    BleakScanner = None  # type: ignore
    BleakClient = None   # type: ignore

HR_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HR_CHAR_UUID    = "00002a37-0000-1000-8000-00805f9b34fb"
BATTERY_SERVICE_UUID = "0000180f-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL_UUID   = "00002a19-0000-1000-8000-00805f9b34fb"

IS_MAC = platform.system() == "Darwin"


# -------------------- Klubblogga --------------------
def make_logo_label(max_h: int = 36) -> Optional[QtWidgets.QLabel]:
    try:
        p1 = Path(__file__).resolve().parent / "sss_logga.png"
    except Exception:
        p1 = Path.cwd() / "sss_logga.png"
    if not p1.exists():
        return None
    pm = QtGui.QPixmap(str(p1))
    if pm.isNull():
        return None
    lbl = QtWidgets.QLabel()
    lbl.setObjectName("clubLogo")
    lbl.setPixmap(pm.scaledToHeight(max_h, QtCore.Qt.SmoothTransformation))
    lbl.setSizePolicy(QtWidgets.QSizePolicy.Minimum, QtWidgets.QSizePolicy.Fixed)
    lbl.setCursor(QtCore.Qt.PointingHandCursor)
    lbl.setToolTip("Sundsvalls Simsällskap")
    return lbl


# -------------------- CSV-register --------------------
class SensorRegistry:
    """
    Persistens: ~/.ble_hrm_gui/sensors.csv
    Kolumner: device_id,name,max_hr,autoconnect,avatar
    """
    def __init__(self, csv_path: Optional[Path] = None):
        if csv_path is None:
            root = Path.home() / ".ble_hrm_gui"
            root.mkdir(parents=True, exist_ok=True)
            csv_path = root / "sensors.csv"
        self.csv_path = csv_path
        self._data: Dict[str, Dict[str, Optional[int] | str | int]] = {}
        self._load()

    def _load(self):
        self._data.clear()
        try:
            with open(self.csv_path, "r", encoding="utf-8", newline="") as f:
                rd = csv.DictReader(f)
                for row in rd:
                    dev = (row.get("device_id", "") or "").strip().lower()
                    if not dev:
                        continue
                    name = (row.get("name", "") or "").strip()
                    mh_txt = (row.get("max_hr", "") or "").strip()
                    mh = int(mh_txt) if mh_txt.isdigit() else None
                    ac_txt = (row.get("autoconnect", "") or "").strip().lower()
                    ac = 1 if ac_txt in ("1", "true", "yes", "y") else 0
                    avatar = (row.get("avatar", "") or "").strip()
                    self._data[dev] = {"name": name, "max_hr": mh, "autoconnect": ac, "avatar": avatar}
        except FileNotFoundError:
            pass

    def _save(self):
        tmp = self.csv_path.with_suffix(".csv.tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["device_id", "name", "max_hr", "autoconnect", "avatar"])
            for dev in sorted(self._data.keys()):
                row = self._data[dev]
                wr.writerow([
                    dev,
                    row.get("name", "") or "",
                    "" if row.get("max_hr") in (None, "") else int(row["max_hr"]),
                    1 if (row.get("autoconnect", 0) in (1, "1", True)) else 0,
                    row.get("avatar", "") or ""
                ])
        os.replace(tmp, self.csv_path)

    def get_name(self, dev_id: Optional[str]) -> str:
        if not dev_id:
            return ""
        r = self._data.get(dev_id.lower())
        return "" if not r else (r.get("name", "") or "")

    def set_name(self, dev_id: str, name: str):
        dev_id = dev_id.lower()
        r = self._data.get(dev_id, {"name": "", "max_hr": None, "autoconnect": 0, "avatar": ""})
        r["name"] = name.strip()
        self._data[dev_id] = r
        self._save()

    def get_max_hr(self, dev_id: Optional[str]) -> Optional[int]:
        if not dev_id:
            return None
        r = self._data.get(dev_id.lower())
        return None if not r else (int(r["max_hr"]) if r.get("max_hr") not in (None, "") else None)

    def set_max_hr(self, dev_id: str, max_hr: Optional[int]):
        dev_id = dev_id.lower()
        r = self._data.get(dev_id, {"name": "", "max_hr": None, "autoconnect": 0, "avatar": ""})
        r["max_hr"] = (int(max_hr) if (max_hr is not None and int(max_hr) > 0) else None)
        self._data[dev_id] = r
        self._save()

    def get_autoconnect(self, dev_id: Optional[str]) -> bool:
        if not dev_id:
            return False
        r = self._data.get(dev_id.lower())
        return bool(r and (r.get("autoconnect", 0) in (1, "1", True)))

    def set_autoconnect(self, dev_id: str, ac: bool):
        dev_id = dev_id.lower()
        r = self._data.get(dev_id, {"name": "", "max_hr": None, "autoconnect": 0, "avatar": ""})
        r["autoconnect"] = 1 if ac else 0
        self._data[dev_id] = r
        self._save()

    def get_avatar(self, dev_id: Optional[str]) -> str:
        if not dev_id:
            return ""
        r = self._data.get(dev_id.lower())
        return "" if not r else (r.get("avatar", "") or "")

    def set_avatar(self, dev_id: str, avatar: str):
        dev_id = dev_id.lower()
        r = self._data.get(dev_id, {"name": "", "max_hr": None, "autoconnect": 0, "avatar": ""})
        r["avatar"] = avatar
        self._data[dev_id] = r
        self._save()

    def ensure_entry(self, dev_id: str, default_name: str = "default"):
        dev_id = dev_id.lower()
        if dev_id not in self._data:
            self._data[dev_id] = {"name": default_name, "max_hr": None, "autoconnect": 1, "avatar": ""}
            self._save()

    def autoconnect_devices(self) -> List[str]:
        return [d for d, r in self._data.items() if r.get("autoconnect", 0) in (1, "1", True)]

    def delete_device(self, dev_id: str):
        dev_id = dev_id.lower()
        if dev_id in self._data:
            del self._data[dev_id]
            self._save()


# -------------------- Gemensam kanalbas --------------------
class BaseChannel(QtCore.QObject):
    updated = QtCore.Signal()
    closed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.name_hint: str = ""
        self.max_hr_hint: Optional[int] = None

    def snapshot(self) -> Dict[str, str]:
        raise NotImplementedError

    def open(self, *args, **kwargs):
        raise NotImplementedError

    def close(self, *args, **kwargs):
        raise NotImplementedError


# -------------------- BLE HRM-kanal (klassisk reconnect + rescan) --------------------
class BleHrmChannel(BaseChannel):
    MIN_BACKOFF = 2.0
    MAX_BACKOFF = 15.0

    # Om vi inte får HR-notify på länge => vi betraktar det som "stale connection".
    # MEN: vi gör det "snällt": vi disconnectar och reconnectar klassiskt.
    STALE_NO_NOTIFY_SEC = 10.0

    # Scan-konfiguration när macOS tappar "device with address ... not found"
    RESCAN_TIMEOUT_SEC = 7.5

    def __init__(self, device_id: str, display_name: str = "", parent=None):
        super().__init__(parent)
        self.device_id = str(device_id).lower()
        self.display_name = display_name or self.device_id

        self.hr_bpm: Optional[int] = None
        self.rr_ms: Optional[float] = None
        self.battery_pct: Optional[int] = None
        self.last_seen: float = 0.0
        self.status: str = "Init"

        self._worker: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()

        # intern state
        self._client: Optional[BleakClient] = None
        self._last_notify_ts: float = 0.0
        self._disconnect_flag: bool = False

    @staticmethod
    def _parse_hr_measurement(data: bytes) -> Tuple[Optional[int], Optional[float]]:
        if not data:
            return None, None
        flags = data[0]
        idx = 1
        hr_16bit = bool(flags & 0x01)

        if hr_16bit and len(data) >= 3:
            hr = int.from_bytes(data[idx:idx + 2], "little")
            idx += 2
        elif len(data) >= 2:
            hr = data[idx]
            idx += 1
        else:
            hr = None

        rr_ms = None
        if len(data) >= idx + 2:
            last_rr = data[-2:]
            rr_ms = int.from_bytes(last_rr, "little") * (1000.0 / 1024.0)

        return int(hr) if hr is not None else None, (round(rr_ms, 1) if rr_ms is not None else None)

    async def _rescan_for_target(self) -> Optional[str]:
        """
        På macOS händer det att "device with address ... was not found" när man går ur/kommer in i räckvidd.
        Då scannar vi och försöker hitta:
          - exakt samma identifier (om den fortfarande annonserar)
          - annars enhet med samma namn (display_name) och HR-service.
        Returnerar ny identifier (lower) eller None.
        """
        if BleakScanner is None:
            return None

        want_id = (self.device_id or "").lower()
        want_name = (self.display_name or "").strip().lower()

        try:
            self.status = "Skannar…"; self.updated.emit()
            devs = await BleakScanner.discover(timeout=self.RESCAN_TIMEOUT_SEC)
        except Exception as e:
            dprint("rescan error:", e)
            return None

        best_id = None

        for d in devs:
            did = (getattr(d, "address", None) or getattr(d, "identifier", None) or "")
            did_l = str(did).lower()
            nm = (getattr(d, "name", "") or "").strip().lower()

            # 1) exakt identifier?
            if want_id and did_l == want_id:
                return did_l

            # 2) namn-match (Polar/Verity etc) och HR service i metadata om möjligt
            # BleakDevice kan ha .metadata / .details beroende plattform; vi gör det försiktigt.
            if want_name and nm and want_name in nm:
                best_id = did_l

        # Om vi hittade namn-match, använd den.
        return best_id

    async def _connect_client(self) -> BleakClient:
        """
        Skapar och ansluter klient. Om connect misslyckas med "not found" -> rescan och uppdatera device_id och prova igen.
        """
        if BleakClient is None:
            raise RuntimeError("bleak saknas (pip install bleak)")

        # först försök direkt på nuvarande id
        last_err: Optional[Exception] = None

        for attempt in range(2):
            target = self.device_id
            client = BleakClient(target)

            def _on_disconnect(_client):
                self._disconnect_flag = True

            try:
                # många bleak-versioner stödjer denna
                with contextlib.suppress(Exception):
                    client.set_disconnected_callback(_on_disconnect)

                self.status = "Ansluter…"; self.updated.emit()
                await client.connect(timeout=10.0)

                if not getattr(client, "is_connected", False):
                    raise RuntimeError("Kunde inte ansluta")

                return client

            except Exception as e:
                last_err = e
                msg = str(e)
                dprint(f"[{self.device_id}] connect error:", msg)

                # klassiska macOS-felet -> rescan och prova igen
                if attempt == 0 and ("was not found" in msg.lower() or "not found" in msg.lower()):
                    new_id = await self._rescan_for_target()
                    if new_id and new_id != self.device_id:
                        dprint("Rescan uppdaterade device_id:", self.device_id, "->", new_id)
                        self.device_id = new_id
                        continue

                # annars ge upp
                with contextlib.suppress(Exception):
                    await client.disconnect()
                break

        raise RuntimeError(str(last_err) if last_err else "Connect misslyckades")

    async def _session_once(self) -> str:
        """
        En "klassisk" session:
          connect -> start_notify -> loop tills disconnect/stale/stop -> cleanup -> returnerar orsak.
        Returnerar: "stopped" | "stale" | "disconnected" | "error:<msg>"
        """
        self._disconnect_flag = False
        client = await self._connect_client()
        self._client = client

        self.status = "Ansluten"
        self.updated.emit()

        self._last_notify_ts = time.time()

        def _notify(_handle, data: bytearray):
            hr, rr = self._parse_hr_measurement(bytes(data))
            now = time.time()
            if hr is not None:
                self.hr_bpm = int(hr)
            if rr is not None:
                self.rr_ms = float(rr)
            self.last_seen = now
            self._last_notify_ts = now
            self.status = "Aktiv"
            self.updated.emit()

        # battery (read once, and optionally poll)
        async def read_battery_once():
            with contextlib.suppress(Exception):
                data = await client.read_gatt_char(BATTERY_LEVEL_UUID)
                if data and len(data) >= 1:
                    self.battery_pct = int(data[0])
                    self.updated.emit()

        try:
            await client.start_notify(HR_CHAR_UUID, _notify)
        except Exception as e:
            # vissa enheter kan kräva att man är "rätt" kopplad; behandla som error -> reconnect senare
            raise RuntimeError(f"start_notify misslyckades: {e}")

        # batteri: försök läsa en gång
        with contextlib.suppress(Exception):
            await read_battery_once()

        # Loop: klassiskt
        try:
            while not self._stop_evt.is_set():
                # om vi tappat anslutning
                if self._disconnect_flag or not getattr(client, "is_connected", False):
                    return "disconnected"

                # "stale": inga HR-notifier på länge => disconnecta snällt
                if (time.time() - self._last_notify_ts) > self.STALE_NO_NOTIFY_SEC:
                    self.status = "Tystnad – reconnectar"
                    self.updated.emit()
                    return "stale"

                await asyncio.sleep(0.25)

            return "stopped"

        finally:
            # cleanup i rätt ordning
            with contextlib.suppress(BaseException):
                await client.stop_notify(HR_CHAR_UUID)
            with contextlib.suppress(BaseException):
                await client.disconnect()
            self._client = None

    async def _run_async(self):
        backoff = self.MIN_BACKOFF

        # liten jitter
        with contextlib.suppress(Exception):
            await asyncio.sleep(random.uniform(0.1, 0.6))

        while not self._stop_evt.is_set():
            try:
                reason = await self._session_once()

                if reason == "stopped":
                    break

                # snabbare efter stale/disconnect
                backoff = self.MIN_BACKOFF
                self.status = f"Frånkopplad – återansluter om {int(backoff)}s"
                self.updated.emit()
                await asyncio.sleep(backoff + random.uniform(0.0, 0.5))
                continue

            except Exception as e:
                if self._stop_evt.is_set():
                    break
                dprint(f"[{self.device_id}] reconnect in {int(backoff)}s – {e}")
                self.status = f"Frånkopplad – återansluter om {int(backoff)}s"
                self.updated.emit()
                await asyncio.sleep(backoff + random.uniform(0.0, 0.8))
                backoff = min(backoff * 1.7, self.MAX_BACKOFF)
                continue

        self.status = "Stängd"
        self.closed.emit()
        self.updated.emit()

    def open(self, *_args, **_kwargs):
        if BleakClient is None:
            self.status = "bleak saknas (pip install bleak)"
            self.updated.emit()
            return
        if self._worker and self._worker.is_alive():
            return
        self._stop_evt.clear()

        def _bg():
            try:
                asyncio.run(self._run_async())
            except Exception as e:
                self.status = f"Fel: {e}"
                self.updated.emit()

        self._worker = threading.Thread(target=_bg, name=f"ble-{self.device_id}", daemon=True)
        self._worker.start()

    def close(self, wait: bool = False, timeout: float = 5.0):
        self._stop_evt.set()
        t = self._worker
        if wait and t and t.is_alive():
            t.join(timeout=timeout)
        self._worker = None

    def snapshot(self) -> Dict[str, str]:
        last = f"{int(time.time() - self.last_seen)}s" if self.last_seen else ""
        return {
            "device": self.device_id,
            "tx": "BLE",
            "hr": str(self.hr_bpm or ""),
            "rr": str(self.rr_ms or ""),
            "rssi": "",     # RSSI borttaget
            "bars": "0",    # signalbars = 0 eftersom RSSI borttaget
            "battery": (str(self.battery_pct) if self.battery_pct is not None else ""),
            "last": last,
            "status": self.status,
            "name": self.display_name or "",
        }


# -------------------- DEMO-kanal --------------------
class DemoChannel(BaseChannel):
    _next_id = 1

    def __init__(self, base_hr: int = 75, max_hr_hint: int = 190, parent=None):
        super().__init__(parent)
        self.device_id = f"demo-{DemoChannel._next_id}"
        DemoChannel._next_id += 1
        self.status = "DEMO"
        self._hr = base_hr
        self._rr = None
        self._last = time.time()
        self._phase = random.random() * math.tau
        self._max_hint = max_hr_hint
        self.max_hr_hint = max_hr_hint
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(900)
        self._timer.timeout.connect(self._tick)

    def open(self):
        self._timer.start()
        self.updated.emit()

    def close(self, *_, **__):
        self._timer.stop()
        self.closed.emit()

    def _tick(self):
        t = time.time()
        target = int(0.65 * self._max_hint + 0.17 * self._max_hint * math.sin(self._phase + t * 0.35))
        self._hr += int((target - self._hr) * 0.28 + random.uniform(-2, 2))
        self._hr = max(45, min(self._hr, int(0.98 * self._max_hint)))
        self._rr = round(60000.0 / max(self._hr, 30), 1)
        self._last = t
        self.updated.emit()

    def snapshot(self) -> Dict[str, str]:
        return {
            "device": self.device_id,
            "tx": "DEMO",
            "hr": str(int(self._hr)),
            "rr": str(self._rr or ""),
            "rssi": "",
            "bars": "0",
            "battery": "",
            "last": f"{int(time.time() - self._last)}s",
            "status": self.status
        }


# -------------------- UI-hjälp (zonfärg, sparkline, avatar) --------------------
def zone_style(percent: Optional[float]) -> Tuple[str, str]:
    if percent is None:
        return ("qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #E6F0FF, stop:1 #DDEBFB)", "#0A2433")
    p = percent
    if p <= 50:
        bg = "#E4F2FF,#D8ECFF"
    elif p <= 60:
        bg = "#E7FFF7,#D6FBF0"
    elif p <= 70:
        bg = "#E9FFE7,#DAFAD4"
    elif p <= 80:
        bg = "#FFF7D9,#FFEFC0"
    elif p <= 90:
        bg = "#FFE8D6,#FFD6BA"
    else:
        bg = "#FFE0E0,#FFD1D1"
    g = f"qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {bg.split(',')[0]}, stop:1 {bg.split(',')[1]})"
    return (g, "#0A2433")


class Sparkline(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.values: Deque[float] = deque(maxlen=90)
        self.setMinimumHeight(34)
        self._thin_pen = QtGui.QPen(QtGui.QColor(40, 40, 40, 160), 2)
        self._dash_pen = QtGui.QPen(QtGui.QColor(40, 40, 40, 80), 1, QtCore.Qt.DashLine)

    def append(self, v: Optional[float]):
        if v is None:
            return
        self.values.append(float(v))
        self.update()

    def paintEvent(self, ev: QtGui.QPaintEvent):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QtCore.Qt.transparent)
        if not self.values:
            p.setPen(self._dash_pen)
            p.drawLine(10, h - 10, w - 10, h - 10)
            return
        vals = list(self.values)
        vmin, vmax = min(vals), max(vals)
        if vmax - vmin < 8:
            vmax = vmin + 8
        path = QtGui.QPainterPath()

        def map_xy(i, v):
            x = 10 + (w - 20) * (i / (len(vals) - 1 if len(vals) > 1 else 1))
            y = 8 + (h - 16) * (1 - (v - vmin) / (vmax - vmin))
            return x, y

        x0, y0 = map_xy(0, vals[0])
        path.moveTo(x0, y0)
        for i, v in enumerate(vals[1:], 1):
            x, y = map_xy(i, v)
            path.lineTo(x, y)

        p.setPen(self._thin_pen)
        p.drawPath(path)

        avg = sum(vals) / len(vals)
        _, yavg = map_xy(0, avg)
        p.setPen(self._dash_pen)
        p.drawLine(10, int(yavg), w - 10, int(yavg))


class RoundAvatar(QtWidgets.QLabel):
    def __init__(self, size=60, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._emoji = ""
        self._pix: Optional[QtGui.QPixmap] = None

    def setEmoji(self, s: str):
        self._emoji, self._pix = s, None
        self.update()

    def setImagePath(self, path: str):
        pm = QtGui.QPixmap(path)
        self._pix = pm if not pm.isNull() else None
        if self._pix:
            self._emoji = ""
        self.update()

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = self.rect()
        path = QtGui.QPainterPath()
        path.addEllipse(r)
        p.setClipPath(path)
        if self._pix:
            p.drawPixmap(
                r,
                self._pix.scaled(
                    r.size(),
                    QtCore.Qt.KeepAspectRatioByExpanding,
                    QtCore.Qt.SmoothTransformation
                )
            )
        elif self._emoji:
            p.fillRect(r, QtGui.QColor("#E8EEF9"))
            f = p.font()
            f.setPointSize(int(self.height() * 0.6))
            p.setFont(f)
            p.drawText(r, QtCore.Qt.AlignCenter, self._emoji)
        else:
            p.fillRect(r, QtGui.QColor("#E8EEF9"))
            f = p.font()
            f.setPointSize(int(self.height() * 0.5))
            p.setFont(f)
            p.drawText(r, QtCore.Qt.AlignCenter, "🙂")

        p.setClipping(False)
        p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 50)))
        p.drawEllipse(r.adjusted(0, 0, -1, -1))


class AvatarPicker(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Välj avatar")
        self.resize(420, 320)
        self.tabs = QtWidgets.QTabWidget()

        icon_tab = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(icon_tab)
        self.emojis = ["🐬", "🐻", "🐯", "🦊", "🐵", "🐧", "🐸", "🐙", "🐢", "🐳", "⭐️", "⚡️", "🔥", "💎", "🏊", "🏊‍♀️", "🚀", "🎯"]
        for i, emo in enumerate(self.emojis):
            b = QtWidgets.QPushButton(emo)
            b.setFixedSize(48, 48)
            b.clicked.connect(lambda _=False, e=emo: self._pick_emoji(e))
            g.addWidget(b, i // 8, i % 8)
        self.tabs.addTab(icon_tab, "Ikoner")

        file_tab = QtWidgets.QWidget()
        fl = QtWidgets.QVBoxLayout(file_tab)
        self.path_edit = QtWidgets.QLineEdit()
        self.path_edit.setPlaceholderText("Ingen fil vald…")
        btn_browse = QtWidgets.QPushButton("Välj bild…")
        btn_browse.clicked.connect(self._browse)
        fl.addWidget(self.path_edit)
        fl.addWidget(btn_browse)
        fl.addStretch(1)
        self.tabs.addTab(file_tab, "Bild")

        btns = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel)
        self.btnUsePath = QtWidgets.QPushButton("Använd bild")
        btns.addButton(self.btnUsePath, QtWidgets.QDialogButtonBox.ActionRole)
        self.btnUsePath.clicked.connect(self._use_path)
        btns.rejected.connect(self.reject)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.tabs)
        lay.addWidget(btns)
        self.result_avatar = ""

    def _pick_emoji(self, e: str):
        self.result_avatar = e
        self.accept()

    def _browse(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Välj bild", "", "Bilder (*.png *.jpg *.jpeg *.bmp *.svg)"
        )
        if path:
            self.path_edit.setText(path)

    def _use_path(self):
        p = self.path_edit.text().strip()
        if p:
            self.result_avatar = p
            self.accept()


# -------------------- Monitor-kort --------------------
class MonitorCard(QtWidgets.QFrame):
    def __init__(self, channel: BaseChannel, registry: SensorRegistry, alarm_threshold: int = 90, parent=None):
        super().__init__(parent)
        self.ch = channel
        self.reg = registry
        self.alarm_threshold = alarm_threshold
        self._last_alarm_ts = 0.0
        self._alarm_anim = None
        self._alarm_eff = None
        self._disposed = False

        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setObjectName("monitorCard")
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.setMinimumSize(300, 320)

        shadow = QtWidgets.QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QtGui.QColor(0, 0, 0, 45))
        self.setGraphicsEffect(shadow)

        self.avatar = RoundAvatar(size=60)
        self.topLabel = QtWidgets.QLabel("NAME")
        self.topLabel.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)

        self.hrBig = QtWidgets.QLabel("-- bpm")
        self.hrBig.setAlignment(QtCore.Qt.AlignCenter)

        self.percentLabel = QtWidgets.QLabel("--%")
        self.percentLabel.setAlignment(QtCore.Qt.AlignCenter)

        self.batteryLabel = QtWidgets.QLabel("")
        self.spark = Sparkline()
        self.statusLabel = QtWidgets.QLabel("—")
        self.statusLabel.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)

        hdr = QtWidgets.QHBoxLayout()
        hdr.addWidget(self.avatar)
        hdr.addSpacing(10)
        hdr.addWidget(self.topLabel)
        hdr.addStretch(1)
        hdr.addWidget(self.batteryLabel)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        outer.addLayout(hdr)
        outer.addStretch(1)
        outer.addWidget(self.hrBig)
        outer.addWidget(self.percentLabel)
        outer.addStretch(1)
        outer.addWidget(self.spark)
        outer.addWidget(self.statusLabel)

        self.ch.updated.connect(self.refresh)
        self.refresh()

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        with contextlib.suppress(Exception):
            self.ch.updated.disconnect(self.refresh)

        if self._alarm_anim is not None:
            with contextlib.suppress(Exception):
                self._alarm_anim.stop()
            self._alarm_anim.deleteLater()
            self._alarm_anim = None

        if self._alarm_eff is not None:
            with contextlib.suppress(Exception):
                self.setGraphicsEffect(None)
            self._alarm_eff.deleteLater()
            self._alarm_eff = None

    def _apply_font_sizes(self):
        w = max(self.width(), 240)

        def setpt(lbl, pt, bold=False):
            f = lbl.font()
            f.setPointSize(pt)
            f.setBold(bold)
            lbl.setFont(f)

        setpt(self.topLabel, max(12, int(w * 0.05)), True)
        setpt(self.hrBig, max(34, int(w * 0.16)), True)
        setpt(self.percentLabel, max(18, int(w * 0.085)), True)
        setpt(self.statusLabel, max(9, int(w * 0.03)))
        setpt(self.batteryLabel, max(9, int(w * 0.03)))

    def resizeEvent(self, e: QtGui.QResizeEvent):
        super().resizeEvent(e)
        self._apply_font_sizes()

    def refresh(self):
        if self._disposed:
            return
        snap = self.ch.snapshot()
        dev_id = snap.get("device", "")

        name = (self.reg.get_name(dev_id) or getattr(self.ch, "name_hint", "") or snap.get("name", "")).strip()
        self.topLabel.setText((name or "DEFAULT").upper())
        self.topLabel.setToolTip(dev_id or "")

        avatar = self.reg.get_avatar(dev_id)
        if avatar:
            if Path(avatar).exists():
                self.avatar.setImagePath(avatar)
            else:
                self.avatar.setEmoji(avatar)
        else:
            self.avatar.setEmoji("")

        hr_txt = snap.get("hr", "")
        hr = int(hr_txt) if hr_txt and hr_txt.lstrip("-").isdigit() else None
        self.hrBig.setText(f"{hr:02d} bpm" if hr is not None else "-- bpm")
        self.spark.append(hr)

        max_hr = self.reg.get_max_hr(dev_id) or getattr(self.ch, "max_hr_hint", None)
        percent = round(100.0 * hr / max_hr, 0) if (hr is not None and max_hr and max_hr > 0) else None
        self.percentLabel.setText(f"{int(percent)}%" if percent is not None else "--%")

        batt_txt = snap.get("battery", "")
        if batt_txt and batt_txt.isdigit():
            batt = int(batt_txt)
            if batt >= 50:
                col = "#166534"
            elif batt >= 20:
                col = "#92400E"
            else:
                col = "#991B1B"
            self.batteryLabel.setText(f"🔋{batt}%")
            self.batteryLabel.setStyleSheet(f"color: {col};")
        else:
            self.batteryLabel.setText("")

        bg, fg = zone_style(percent)
        self.setStyleSheet(
            f"#monitorCard {{ border-radius: 18px; border: 1px solid rgba(0,0,0,0.08); background: {bg}; }} "
            f"#monitorCard QLabel {{ color: {fg}; }}"
        )

        self.statusLabel.setText(f"{snap.get('last','—')}  {snap.get('status','')}".strip())
        self._apply_font_sizes()


# -------------------- Logger --------------------
class DataLogger(QtCore.QObject):
    running_changed = QtCore.Signal(bool)

    def __init__(self, registry: SensorRegistry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.dir: Optional[Path] = None
        self._handles: Dict[str, object] = {}
        self._connected: List[BaseChannel] = []
        self._running = False

    def sanitize(self, s: str) -> str:
        return "".join(c for c in s if c.isalnum() or c in ("-", "_", " ")).strip().replace(" ", "_")

    def connect_channels(self, channels: List[BaseChannel]):
        for ch in self._connected:
            with contextlib.suppress(Exception):
                ch.updated.disconnect(self._on_update)
        self._connected = list(channels)
        for ch in self._connected:
            ch.updated.connect(self._on_update)

    def start(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._running = True
        self.running_changed.emit(True)

    def stop(self):
        self._running = False
        self.running_changed.emit(False)
        for fh in self._handles.values():
            with contextlib.suppress(Exception):
                fh.close()
        self._handles.clear()

    def _on_update(self):
        if not self._running or self.dir is None:
            return
        ch = self.sender()
        if not isinstance(ch, BaseChannel):
            return
        snap = ch.snapshot()
        dev_id = snap.get("device", "")
        if not dev_id:
            return

        name = self.registry.get_name(dev_id) or getattr(ch, "name_hint", "") or "sensor"
        hr_txt = snap.get("hr", "")
        rr_txt = snap.get("rr", "")
        hr = int(hr_txt) if hr_txt and hr_txt.lstrip("-").isdigit() else None
        max_hr = self.registry.get_max_hr(dev_id) or getattr(ch, "max_hr_hint", None)
        pct = round(100.0 * hr / max_hr, 1) if (hr is not None and max_hr and max_hr > 0) else None

        fh = self._handles.get(dev_id)
        if fh is None:
            fname = f"{self.sanitize(name)}_{dev_id.replace(':','_')}.csv"
            fh = open(self.dir / fname, "a", encoding="utf-8")
            if fh.tell() == 0:
                fh.write("timestamp_iso,device,name,hr,rr_ms,percent_of_max\n")
            self._handles[dev_id] = fh

        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        fh.write(f"{ts},{dev_id},{name},{hr_txt},{rr_txt},{pct if pct is not None else ''}\n")
        fh.flush()


# -------------------- DevicePicker (BLE scan) --------------------
class DevicePickerDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Välj pulsmätare (BLE)")
        self.resize(520, 420)
        self.list = QtWidgets.QListWidget()
        self.list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.btnScan = QtWidgets.QPushButton("Skanna igen")
        self.btnOk = QtWidgets.QPushButton("Lägg till valda")
        self.btnOk.setDefault(True)
        self.btnCancel = QtWidgets.QPushButton("Avbryt")

        btns = QtWidgets.QHBoxLayout()
        btns.addWidget(self.btnScan)
        btns.addStretch(1)
        btns.addWidget(self.btnOk)
        btns.addWidget(self.btnCancel)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Välj dina pulsmätare (Polar/Verity/H10/OH1 etc):"))
        lay.addWidget(self.list)
        lay.addLayout(btns)

        self.btnScan.clicked.connect(self.populate)
        self.btnOk.clicked.connect(self.accept)
        self.btnCancel.clicked.connect(self.reject)

        self._devices: List[Tuple[str, str]] = []
        self.populate(initial=True)

    def populate(self, initial=False):
        self.list.clear()
        self._devices.clear()
        self.list.addItem("Skannar…")
        QtWidgets.QApplication.processEvents()

        found: List[Tuple[str, str]] = []
        try:
            if BleakScanner is None:
                raise RuntimeError("bleak saknas")
            devs = asyncio.run(self._scan())
            for d in devs:
                name = (d.name or "").strip()
                did = getattr(d, "address", None) or getattr(d, "identifier", None) or ""
                low = (name or "").lower()
                if ("polar" in low) or ("verity" in low) or ("sense" in low) or ("h10" in low) or ("oh1" in low) or name:
                    found.append((name or "(namnlös enhet)", str(did)))
        except Exception as e:
            self.list.clear()
            self.list.addItem(f"Skanningsfel: {e}")
            return

        self._devices = found
        self.list.clear()
        for name, did in self._devices:
            it = QtWidgets.QListWidgetItem(f"{name}  —  {did}")
            it.setData(QtCore.Qt.UserRole, (name, did))
            self.list.addItem(it)

        if not initial and not self._devices:
            self.list.addItem("Inga BLE-enheter hittades.")

    async def _scan(self):
        return await BleakScanner.discover(timeout=7.5)

    def selected(self) -> List[Tuple[str, str]]:
        out: List[Tuple[str, str]] = []
        for it in self.list.selectedItems():
            tup = it.data(QtCore.Qt.UserRole)
            if tup:
                out.append(tup)
        return out


# -------------------- Config-sida --------------------
class ConfigPage(QtWidgets.QWidget):
    proceed = QtCore.Signal(list)

    COL_SELECT = 0
    COL_AVATAR = 1
    COL_NAME   = 2
    COL_MAX    = 3
    COL_DEV    = 4
    COL_TYP    = 5
    COL_HR     = 6
    COL_RR     = 7
    COL_BATT   = 8
    COL_AUTO   = 9
    COL_LAST   = 10
    COL_STATUS = 11

    def __init__(self, registry: SensorRegistry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.channels: Dict[int, BaseChannel] = {}
        self.row_for_key: Dict[int, int] = {}
        self._suppress = False

        self.btnAddWildcard = QtWidgets.QPushButton("Lägg till Pulsmätare (BLE)")
        self.spinDemo = QtWidgets.QSpinBox()
        self.spinDemo.setRange(1, 24)
        self.spinDemo.setValue(6)
        self.btnAddDemo = QtWidgets.QPushButton("Lägg till DEMO")
        self.btnReconnectSel = QtWidgets.QPushButton("Återanslut markerade")
        self.btnDelete = QtWidgets.QPushButton("Ta bort markerade")
        self.btnOpenDashboard = QtWidgets.QPushButton("Öppna Dashboard (valda)")
        self.btnQuit = QtWidgets.QPushButton("Avsluta")

        headers = ["Välj", "Avatar", "Namn", "Maxpuls", "Device-ID", "Typ", "HR", "RR", "Batt", "Auto", "Senast", "Status"]
        self.table = QtWidgets.QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked | QtWidgets.QAbstractItemView.SelectedClicked)
        self.table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._ctx_menu)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.verticalHeader().setDefaultSectionSize(60)
        self.table.setColumnWidth(self.COL_AVATAR, 90)

        demoRow = QtWidgets.QHBoxLayout()
        demoRow.addWidget(QtWidgets.QLabel("Demo antal:"))
        demoRow.addWidget(self.spinDemo)
        demoRow.addWidget(self.btnAddDemo)

        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.btnAddWildcard)
        top.addLayout(demoRow)
        top.addWidget(self.btnReconnectSel)
        top.addWidget(self.btnDelete)
        top.addStretch(1)
        self.logo = make_logo_label(36)
        if self.logo:
            top.addWidget(self.logo)
        top.addWidget(self.btnQuit)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.table)
        lay.addWidget(self.btnOpenDashboard)

        self.btnAddWildcard.clicked.connect(self._add_ble_devices)
        self.btnAddDemo.clicked.connect(self.add_demo)
        self.btnReconnectSel.clicked.connect(self.reconnect_selected_rows)
        self.btnDelete.clicked.connect(self.delete_selected_rows)
        self.btnOpenDashboard.clicked.connect(self.open_dashboard)
        self.btnQuit.clicked.connect(self._quit_app)
        self.table.itemChanged.connect(self.on_item_changed)

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh_table)
        self.timer.start()

        QtCore.QTimer.singleShot(300, self._autoconnect_startup)

    def _on_cell_clicked(self, row: int, col: int):
        if col != self.COL_AVATAR:
            return
        mods = QtWidgets.QApplication.keyboardModifiers()
        if mods & QtCore.Qt.ControlModifier:
            dev = self.table.item(row, self.COL_DEV).text() if self.table.item(row, self.COL_DEV) else ""
            if dev:
                self.registry.set_avatar(dev, "")
                it = self.table.item(row, self.COL_AVATAR)
                it.setIcon(QtGui.QIcon())
                it.setText("")
                it.setToolTip("")
            return
        self._choose_avatar_for_row(row)

    def _ctx_menu(self, pos: QtCore.QPoint):
        row = self.table.indexAt(pos).row()
        if row < 0:
            return
        m = QtWidgets.QMenu(self)
        act_pick = m.addAction("Välj avatar…")
        act_clear = m.addAction("Rensa avatar")
        act = m.exec(self.table.viewport().mapToGlobal(pos))
        if act == act_pick:
            self._choose_avatar_for_row(row)
        elif act == act_clear:
            dev = self.table.item(row, self.COL_DEV).text() if self.table.item(row, self.COL_DEV) else ""
            if dev:
                self.registry.set_avatar(dev, "")
                it = self.table.item(row, self.COL_AVATAR)
                it.setIcon(QtGui.QIcon())
                it.setText("")
                it.setToolTip("")

    def _choose_avatar_for_row(self, row: int):
        dev = self.table.item(row, self.COL_DEV).text() if self.table.item(row, self.COL_DEV) else ""
        if not dev:
            QtWidgets.QMessageBox.information(self, "Avatar", "Koppla först en riktig enhet (Device-ID).")
            return
        dlg = AvatarPicker(self)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            avatar = dlg.result_avatar
            self.registry.set_avatar(dev, avatar)
            it = self.table.item(row, self.COL_AVATAR)
            it.setIcon(QtGui.QIcon())
            it.setText("")
            it.setToolTip("")
            if avatar:
                if Path(avatar).exists():
                    pm = QtGui.QPixmap(avatar)
                    if not pm.isNull():
                        it.setIcon(QtGui.QIcon(pm))
                        self.table.setRowHeight(row, 60)
                        it.setToolTip(Path(avatar).name)
                    else:
                        it.setText("Bild?")
                else:
                    it.setText(avatar)
                    it.setToolTip("Emoji")

    def _quit_app(self):
        self.stop_all()
        w = self.window()
        if isinstance(w, QtWidgets.QMainWindow):
            w.close()
        else:
            QtWidgets.QApplication.quit()

    def stop_all(self):
        self.timer.stop()
        for ch in list(self.channels.values()):
            with contextlib.suppress(Exception):
                ch.close()
        self.channels.clear()
        self.row_for_key.clear()
        self.table.setRowCount(0)

    def _autoconnect_startup(self):
        devs = self.registry.autoconnect_devices()
        delay_step_ms = 800
        for i, dev_id in enumerate(devs):
            def _add_open(did=dev_id):
                ch = BleHrmChannel(did, display_name=self.registry.get_name(did))
                ch.updated.connect(self.refresh_table)
                ch.open()
                self._append_row(ch, "BLE", autoconnect=True)
            QtCore.QTimer.singleShot(i * delay_step_ms, _add_open)

    def _add_ble_devices(self):
        dlg = DevicePickerDialog(self)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return
        for name, did in dlg.selected():
            ch = BleHrmChannel(did, display_name=name)
            ch.updated.connect(self.refresh_table)
            ch.open()
            self.registry.ensure_entry(did, default_name=(name or "default"))
            self.registry.set_autoconnect(did, True)
            self._append_row(ch, "BLE", autoconnect=True)

    def add_demo(self):
        for _ in range(self.spinDemo.value()):
            demo = DemoChannel(base_hr=random.randint(65, 85), max_hr_hint=random.randint(175, 200))
            demo.updated.connect(self.refresh_table)
            demo.open()
            self._append_row(demo, "DEMO", autoconnect=False)

    def _append_row(self, ch: BaseChannel, typ: str, autoconnect: bool):
        key = max(self.row_for_key.keys(), default=0) + 1
        self.channels[key] = ch

        row = self.table.rowCount()
        self.table.insertRow(row)
        self.row_for_key[key] = row

        chk = QtWidgets.QTableWidgetItem()
        chk.setCheckState(QtCore.Qt.Checked)
        chk.setFlags(chk.flags() | QtCore.Qt.ItemIsUserCheckable)
        self.table.setItem(row, self.COL_SELECT, chk)

        av_item = QtWidgets.QTableWidgetItem("")
        av_item.setFlags(av_item.flags() & ~QtCore.Qt.ItemIsEditable)
        self.table.setItem(row, self.COL_AVATAR, av_item)

        name_item = QtWidgets.QTableWidgetItem("")
        name_item.setFlags(name_item.flags() | QtCore.Qt.ItemIsEditable)
        max_item = QtWidgets.QTableWidgetItem("")
        max_item.setFlags(max_item.flags() | QtCore.Qt.ItemIsEditable)
        self.table.setItem(row, self.COL_NAME, name_item)
        self.table.setItem(row, self.COL_MAX, max_item)

        for col in range(self.COL_DEV, self.COL_STATUS + 1):
            self.table.setItem(row, col, QtWidgets.QTableWidgetItem(""))

        self.table.item(row, self.COL_TYP).setText(typ)

        auto_item = QtWidgets.QTableWidgetItem()
        auto_item.setFlags(auto_item.flags() | QtCore.Qt.ItemIsUserCheckable)
        auto_item.setCheckState(QtCore.Qt.Checked if autoconnect else QtCore.Qt.Unchecked)
        self.table.setItem(row, self.COL_AUTO, auto_item)

        self.refresh_table()

    def on_item_changed(self, item: QtWidgets.QTableWidgetItem):
        if self._suppress:
            return
        row, col = item.row(), item.column()
        dev_id = self.table.item(row, self.COL_DEV).text() if self.table.item(row, self.COL_DEV) else ""
        ch = self._channel_for_row(row)

        if dev_id:
            if col == self.COL_NAME:
                self.registry.set_name(dev_id, item.text().strip() or "")
            elif col == self.COL_MAX:
                txt = item.text().strip()
                if txt == "":
                    self.registry.set_max_hr(dev_id, None)
                else:
                    try:
                        v = int(txt)
                        if 60 <= v <= 230:
                            self.registry.set_max_hr(dev_id, v)
                        else:
                            raise ValueError()
                    except Exception:
                        QtWidgets.QMessageBox.warning(self, "Ogiltig maxpuls", "Ange 60–230.")
                        self._suppress = True
                        try:
                            mh = self.registry.get_max_hr(dev_id)
                            item.setText("" if mh is None else str(mh))
                        finally:
                            self._suppress = False
            elif col == self.COL_AUTO:
                self.registry.set_autoconnect(dev_id, item.checkState() == QtCore.Qt.Checked)
            return

        if ch:
            if col == self.COL_NAME:
                ch.name_hint = item.text().strip()
            elif col == self.COL_MAX:
                txt = item.text().strip()
                if txt == "":
                    ch.max_hr_hint = None
                else:
                    try:
                        v = int(txt)
                        if 60 <= v <= 230:
                            ch.max_hr_hint = v
                        else:
                            raise ValueError()
                    except Exception:
                        QtWidgets.QMessageBox.warning(self, "Ogiltig maxpuls", "Ange 60–230.")
                        self._suppress = True
                        try:
                            item.setText("" if ch.max_hr_hint is None else str(ch.max_hr_hint))
                        finally:
                            self._suppress = False

    def _channel_for_row(self, row: int) -> Optional[BaseChannel]:
        for k, r in self.row_for_key.items():
            if r == row:
                return self.channels.get(k)
        return None

    def refresh_table(self):
        self._suppress = True
        try:
            for key, row in list(self.row_for_key.items()):
                ch = self.channels.get(key)
                snap = ch.snapshot() if ch else {}
                dev = snap.get("device", "")

                self.table.item(row, self.COL_DEV).setText(dev)
                self.table.item(row, self.COL_HR).setText(snap.get("hr", ""))
                self.table.item(row, self.COL_RR).setText(snap.get("rr", ""))

                batt_txt = snap.get("battery", "")
                self.table.item(row, self.COL_BATT).setText((batt_txt + "%") if batt_txt else "")

                self.table.item(row, self.COL_LAST).setText(snap.get("last", ""))
                self.table.item(row, self.COL_STATUS).setText(snap.get("status", ""))

                name_item = self.table.item(row, self.COL_NAME)
                max_item = self.table.item(row, self.COL_MAX)

                if dev:
                    if (self.registry.get_name(dev) == "" and self.registry.get_max_hr(dev) is None):
                        self.registry.ensure_entry(dev, default_name=(snap.get("name", "") or "default"))

                if name_item and not name_item.text().strip():
                    nm = None
                    if dev:
                        nm = self.registry.get_name(dev)
                    if not nm and hasattr(ch, "name_hint") and ch.name_hint:
                        nm = ch.name_hint
                    if not nm:
                        nm = snap.get("name", "") or ""
                    name_item.setText(nm or "")

                if max_item and not max_item.text().strip():
                    if dev:
                        mh = self.registry.get_max_hr(dev)
                    else:
                        mh = getattr(ch, "max_hr_hint", None)
                    max_item.setText("" if mh is None else str(mh))

                it = self.table.item(row, self.COL_AVATAR)
                it.setIcon(QtGui.QIcon())
                it.setText("")
                it.setToolTip("")
                avatar = self.registry.get_avatar(dev) if dev else ""
                if avatar:
                    if Path(avatar).exists():
                        pm = QtGui.QPixmap(avatar)
                        if not pm.isNull():
                            it.setIcon(QtGui.QIcon(pm))
                            self.table.setRowHeight(row, 60)
                            it.setToolTip(Path(avatar).name)
                        else:
                            it.setText("Bild?")
                    else:
                        it.setText(avatar)
                        it.setToolTip("Emoji")

                auto_item = self.table.item(row, self.COL_AUTO)
                if auto_item and dev:
                    ac = self.registry.get_autoconnect(dev)
                    auto_item.setCheckState(QtCore.Qt.Checked if ac else QtCore.Qt.Unchecked)
        finally:
            self._suppress = False

    def selected_channels(self) -> List[BaseChannel]:
        chans: List[BaseChannel] = []
        for key, row in self.row_for_key.items():
            it = self.table.item(row, self.COL_SELECT)
            if it and it.checkState() == QtCore.Qt.Checked and key in self.channels:
                chans.append(self.channels[key])
        return chans

    def open_dashboard(self):
        chans = self.selected_channels()
        if not chans:
            QtWidgets.QMessageBox.information(self, "Välj kanaler", "Markera minst en kanal (kolumn 'Välj').")
        else:
            self.proceed.emit(chans)

    def delete_selected_rows(self):
        sel = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()}, reverse=True)
        if not sel:
            QtWidgets.QMessageBox.information(self, "Ta bort", "Markera rad(er) att ta bort.")
            return

        for row in sel:
            key_to_remove = None
            for k, r in self.row_for_key.items():
                if r == row:
                    key_to_remove = k
                    break

            dev_id = self.table.item(row, self.COL_DEV).text() if self.table.item(row, self.COL_DEV) else ""

            if key_to_remove is not None:
                ch = self.channels.pop(key_to_remove, None)
                if ch:
                    with contextlib.suppress(Exception):
                        ch.close()
                self.row_for_key.pop(key_to_remove, None)

            if dev_id:
                self.registry.delete_device(dev_id)

            self.table.removeRow(row)

            for k in list(self.row_for_key.keys()):
                if self.row_for_key[k] > row:
                    self.row_for_key[k] -= 1

    def reconnect_selected_rows(self):
        sel_rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        if not sel_rows:
            QtWidgets.QMessageBox.information(self, "Återanslut", "Markera rad(er) att återansluta.")
            return

        sel_chans: List[BaseChannel] = []
        for row in sel_rows:
            ch = self._channel_for_row(row)
            if isinstance(ch, BaseChannel):
                sel_chans.append(ch)

        if not sel_chans:
            return

        self.btnReconnectSel.setEnabled(False)

        for ch in sel_chans:
            if isinstance(ch, BleHrmChannel):
                ch.close(wait=True)
            else:
                ch.close()

        delay_step_ms = 800
        for i, ch in enumerate(sel_chans):
            QtCore.QTimer.singleShot(i * delay_step_ms, ch.open)

        total_delay = (len(sel_chans) * delay_step_ms) + 500
        QtCore.QTimer.singleShot(total_delay, lambda: self.btnReconnectSel.setEnabled(True))


# -------------------- Dashboard-sida --------------------
class DashboardPage(QtWidgets.QWidget):
    back = QtCore.Signal()

    def __init__(self, registry: SensorRegistry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.cards: List[MonitorCard] = []
        self.card_min_w = 360
        self.alarm_threshold = 90

        self.logger = DataLogger(registry)

        self.btnBack = QtWidgets.QPushButton("Tillbaka")
        self.btnFullscreen = QtWidgets.QPushButton("Fullskärm")
        self.btnReconnectAll = QtWidgets.QPushButton("Återanslut alla")
        self.btnQuit = QtWidgets.QPushButton("Avsluta")
        self.spinAlarm = QtWidgets.QSpinBox()
        self.spinAlarm.setRange(50, 100)
        self.spinAlarm.setValue(self.alarm_threshold)
        self.btnStartLog = QtWidgets.QPushButton("Starta logg…")
        self.btnStopLog = QtWidgets.QPushButton("Stoppa logg")
        self.btnStopLog.setEnabled(False)

        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.btnBack)
        top.addStretch()
        top.addWidget(self.btnReconnectAll)
        top.addSpacing(16)
        top.addWidget(QtWidgets.QLabel("Larm ≥ %:"))
        top.addWidget(self.spinAlarm)
        top.addSpacing(12)
        top.addWidget(self.btnStartLog)
        top.addWidget(self.btnStopLog)
        top.addSpacing(12)
        top.addWidget(self.btnFullscreen)

        self.logo = make_logo_label(28)
        if self.logo:
            top.addSpacing(10)
            top.addWidget(self.logo)

        top.addWidget(self.btnQuit)

        self.grid = QtWidgets.QGridLayout()
        self.grid.setSpacing(14)
        self.grid.setContentsMargins(8, 8, 8, 8)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(self.grid)

        self.btnBack.clicked.connect(self._go_back)
        self.btnFullscreen.clicked.connect(self.toggle_fullscreen)
        self.btnReconnectAll.clicked.connect(self._reconnect_all)
        self.btnQuit.clicked.connect(self._quit_app)
        self.spinAlarm.valueChanged.connect(self._set_alarm)
        self.btnStartLog.clicked.connect(self._start_logging)
        self.btnStopLog.clicked.connect(self._stop_logging)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._on_timer)

        self._fs = False

    def _on_timer(self):
        for c in list(self.cards):
            try:
                if c is not None and c.parent() is not None:
                    c.refresh()
            except RuntimeError:
                pass

    def _go_back(self):
        self.cleanup()
        self.back.emit()

    def _clear_grid(self):
        while self.grid.count():
            it = self.grid.takeAt(0)
            w = it.widget()
            if w:
                w.setParent(None)

    def cleanup(self):
        with contextlib.suppress(Exception):
            self._timer.stop()
        with contextlib.suppress(Exception):
            self.logger.stop()
        with contextlib.suppress(Exception):
            self.logger.connect_channels([])

        old_cards = self.cards
        self.cards = []
        for c in old_cards:
            with contextlib.suppress(Exception):
                c.dispose()
            with contextlib.suppress(Exception):
                c.setParent(None)
            with contextlib.suppress(Exception):
                c.deleteLater()
        self._clear_grid()

    def toggle_fullscreen(self):
        w = self.window()
        if not isinstance(w, QtWidgets.QMainWindow):
            return
        if self._fs:
            w.showNormal()
        else:
            w.showFullScreen()
        self._fs = not self._fs

    def _set_alarm(self, v: int):
        self.alarm_threshold = v
        for c in self.cards:
            c.alarm_threshold = v

    def resizeEvent(self, e: QtGui.QResizeEvent):
        super().resizeEvent(e)
        self._relayout()

    def _relayout(self):
        if not self.cards:
            return
        spacing = self.grid.spacing()
        margins = self.grid.contentsMargins()
        avail_w = max(1, self.width() - margins.left() - margins.right())
        cols = max(1, int((avail_w + spacing) // (self.card_min_w + spacing)))
        self._clear_grid()
        for i, card in enumerate(self.cards):
            r, c = divmod(i, cols)
            self.grid.addWidget(card, r, c)

    def set_channels(self, channels: List[BaseChannel]):
        self.cleanup()
        for ch in channels:
            card = MonitorCard(ch, self.registry, alarm_threshold=self.alarm_threshold)
            self.cards.append(card)
        self.logger.connect_channels(channels)
        self._relayout()
        self._timer.start()

    def _start_logging(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Välj loggmapp")
        if not d:
            return
        self.logger.start(Path(d))
        self.btnStartLog.setEnabled(False)
        self.btnStopLog.setEnabled(True)

    def _stop_logging(self):
        self.logger.stop()
        self.btnStartLog.setEnabled(True)
        self.btnStopLog.setEnabled(False)

    def _reconnect_all(self):
        chans: List[BaseChannel] = []
        for c in self.cards:
            ch = getattr(c, "ch", None)
            if isinstance(ch, BaseChannel):
                chans.append(ch)

        for ch in chans:
            if isinstance(ch, BleHrmChannel):
                ch.close(wait=True)
            else:
                ch.close()

        delay_step_ms = 1000
        for i, ch in enumerate(chans):
            QtCore.QTimer.singleShot(i * delay_step_ms, ch.open)

    def _quit_app(self):
        self.cleanup()
        w = self.window()
        if isinstance(w, QtWidgets.QMainWindow):
            w.close()
        else:
            QtWidgets.QApplication.quit()


# -------------------- Huvudfönster --------------------
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("BLE HRM – Modern Dashboard (klassisk reconnect, utan RSSI)")
        self.resize(1280, 800)

        self.registry = SensorRegistry()
        self.page_config = ConfigPage(self.registry)
        self.page_dash = DashboardPage(self.registry)

        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self.page_config)
        self.stack.addWidget(self.page_dash)
        self.setCentralWidget(self.stack)

        self.page_config.proceed.connect(self.open_dashboard)
        self.page_dash.back.connect(self.open_config)

        menubar = self.menuBar()
        help_menu = menubar.addMenu("Hjälp")

        act_perm = QtGui.QAction("Bluetooth-behörighet…", self)
        act_perm.triggered.connect(lambda: QtWidgets.QMessageBox.information(
            self,
            "Bluetooth",
            "macOS: Systeminställningar → Integritet & säkerhet → Bluetooth → ge Terminal/iTerm behörighet.\n"
            "Se till att sensorn blinkar BLÅTT (BLE-läge) och att Polar Flow-appen är stängd.\n\n"
            "Tips: kör med DEBUG_BLE=1 för logg."
        ))
        help_menu.addAction(act_perm)

    def open_dashboard(self, channels: List[BaseChannel]):
        self.page_dash.set_channels(channels)
        self.stack.setCurrentWidget(self.page_dash)

    def open_config(self):
        with contextlib.suppress(Exception):
            self.page_dash.cleanup()
        self.stack.setCurrentWidget(self.page_config)

    def closeEvent(self, event: QtGui.QCloseEvent):
        with contextlib.suppress(Exception):
            self.page_dash.cleanup()
        with contextlib.suppress(Exception):
            self.page_config.stop_all()
        super().closeEvent(event)


# -------------------- Palett --------------------
def apply_light_palette():
    QtWidgets.QApplication.setStyle("Fusion")
    app = QtWidgets.QApplication.instance()
    pal = QtGui.QPalette()
    panel = QtGui.QColor("#F4F7FB")
    base = QtGui.QColor("#FFFFFF")
    text = QtGui.QColor("#0A2433")
    pal.setColor(QtGui.QPalette.Window, panel)
    pal.setColor(QtGui.QPalette.WindowText, text)
    pal.setColor(QtGui.QPalette.Base, base)
    pal.setColor(QtGui.QPalette.AlternateBase, QtGui.QColor("#EEF3FA"))
    pal.setColor(QtGui.QPalette.ToolTipBase, base)
    pal.setColor(QtGui.QPalette.ToolTipText, text)
    pal.setColor(QtGui.QPalette.Text, text)
    pal.setColor(QtGui.QPalette.Button, QtGui.QColor("#F0F5FF"))
    pal.setColor(QtGui.QPalette.ButtonText, text)
    pal.setColor(QtGui.QPalette.Highlight, QtGui.QColor("#3B82F6"))
    pal.setColor(QtGui.QPalette.HighlightedText, QtGui.QColor("#FFFFFF"))
    app.setPalette(pal)
    app.setFont(QtGui.QFont("Helvetica Neue", 11))


def main():
    app = QtWidgets.QApplication(sys.argv)
    apply_light_palette()
    win = MainWindow()
    win.show()
    rc = app.exec()
    sys.exit(rc)


if __name__ == "__main__":
    main()
