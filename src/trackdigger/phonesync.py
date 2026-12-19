"""Set up Syncthing to copy the library to a phone.

TrackDigger doesn't sync anything itself. It talks to the Syncthing running on this computer
(through Syncthing's own local REST API) to share the library folder as *send only*, so a phone
can receive it and nothing done on the phone can change the library. Everything here only
touches Syncthing's settings for that one folder and for the phone you accept.
"""

from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import httpx

FOLDER_ID = "trackdigger-library"
FOLDER_LABEL = "TrackDigger"
# The app's own database and the raw downloads: large, and useless on a phone.
IGNORE = ["/.trackdigger"]


def config_paths() -> list[Path]:
    """Where Syncthing keeps config.xml on this system (first existing one wins)."""
    home = Path.home()
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "Syncthing" / "config.xml"]
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        return [base / "Syncthing" / "config.xml"]
    state = Path(os.environ.get("XDG_STATE_HOME", home / ".local" / "state"))
    config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    return [state / "syncthing" / "config.xml", config / "syncthing" / "config.xml"]


def read_connection(paths: list[Path] | None = None) -> tuple[str, str] | None:
    """(base URL, API key) from Syncthing's config file, or None if it isn't installed."""
    for path in paths or config_paths():
        try:
            gui = ET.parse(path).getroot().find("gui")
        except (OSError, ET.ParseError):
            continue
        if gui is None:
            continue
        key = (gui.findtext("apikey") or "").strip()
        address = (gui.findtext("address") or "127.0.0.1:8384").strip()
        if not key:
            continue
        scheme = "https" if gui.get("tls") == "true" else "http"
        if address.startswith("0.0.0.0"):
            address = "127.0.0.1" + address[len("0.0.0.0") :]
        return f"{scheme}://{address}", key
    return None


class SyncthingError(Exception):
    pass


def same_path(a: str, b: Path) -> bool:
    try:
        return Path(a).expanduser().resolve() == b.expanduser().resolve()
    except OSError:
        return False


@dataclass
class PhoneStatus:
    name: str
    device_id: str
    connected: bool = False
    completion: float | None = None  # percent of the library the phone has


@dataclass
class Status:
    state: str  # "not_installed", "not_running", "ready" or "error"
    message: str = ""
    my_id: str = ""
    folder_state: str = ""  # Syncthing's own word: idle, scanning, syncing...
    folder_configured: bool = False
    folder_path_ok: bool = True
    library_bytes: int = 0
    phones: list[PhoneStatus] = field(default_factory=list)
    waiting: list[dict] = field(default_factory=list)  # devices asking to connect


class Syncthing:
    def __init__(self, base: str, api_key: str, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            base_url=base,
            headers={"X-API-Key": api_key},
            timeout=10,
            transport=transport,
            verify=False,  # Syncthing's own GUI certificate is self-signed, and local only
        )

    @classmethod
    def discover(cls) -> Syncthing | None:
        found = read_connection()
        return cls(*found) if found else None

    def _req(self, method: str, path: str, **kw):
        try:
            r = self.client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise SyncthingError(f"Can't reach Syncthing: {e}") from e
        if r.status_code >= 400:
            raise SyncthingError(f"Syncthing said {r.status_code} for {path}: {r.text[:200]}")
        return r.json() if r.content else None

    # reading -----------------------------------------------------------------------------

    def my_id(self) -> str:
        return self._req("GET", "/rest/system/status")["myID"]

    def find_folder(self, library: Path) -> dict | None:
        """The folder already sharing the library, whatever its id, else None."""
        for f in self._req("GET", "/rest/config/folders"):
            if f["id"] == FOLDER_ID or same_path(f.get("path", ""), library):
                return f
        return None

    def status(self, library: Path) -> Status:
        try:
            me = self.my_id()
            folder = self.find_folder(library)
            pending = self._req("GET", "/rest/cluster/pending/devices") or {}
            st = Status("ready", my_id=me)
            st.waiting = [
                {"id": k, "name": v.get("name") or "New device", "address": v.get("address", "")}
                for k, v in pending.items()
            ]
            if folder:
                st.folder_configured = True
                fs = self._req("GET", "/rest/db/status", params={"folder": folder["id"]})
                st.folder_state = fs.get("state", "")
                st.library_bytes = fs.get("globalBytes", 0)
                conns = self._req("GET", "/rest/system/connections").get("connections", {})
                names = {d["deviceID"]: d.get("name") or d["deviceID"][:7] for d in self._devices()}
                for d in folder.get("devices", []):
                    did = d["deviceID"]
                    if did == me:
                        continue
                    phone = PhoneStatus(
                        names.get(did, did[:7]), did, conns.get(did, {}).get("connected", False)
                    )
                    if phone.connected:
                        try:
                            comp = self._req(
                                "GET",
                                "/rest/db/completion",
                                params={"folder": folder["id"], "device": did},
                            )
                            phone.completion = comp.get("completion")
                        except SyncthingError:
                            pass
                    st.phones.append(phone)
                st.folder_path_ok = same_path(folder.get("path", ""), library)
            return st
        except SyncthingError as e:
            return Status("error", message=str(e))

    def _devices(self) -> list[dict]:
        return self._req("GET", "/rest/config/devices")

    # changing ----------------------------------------------------------------------------

    def ensure_folder(self, library: Path) -> dict:
        """Share the library as send only, without the app's private data. Safe to repeat."""
        library = library.expanduser()
        library.mkdir(parents=True, exist_ok=True)
        folder = self.find_folder(library)
        if folder is None:
            folder = self._req("GET", "/rest/config/defaults/folder")
            folder["id"] = FOLDER_ID
            folder["label"] = FOLDER_LABEL
            folder["devices"] = [{"deviceID": self.my_id()}]
        folder["path"] = str(library)
        folder["type"] = "sendonly"
        # Keep the phone's copy exactly in step: a song deleted here is deleted there.
        folder["fsWatcherEnabled"] = True
        self._req("PUT", f"/rest/config/folders/{folder['id']}", json=folder)
        current = self._req("GET", "/rest/db/ignores", params={"folder": folder["id"]}) or {}
        lines = current.get("ignore") or []
        missing = [p for p in IGNORE if p not in lines]
        if missing:
            self._req(
                "POST",
                "/rest/db/ignores",
                params={"folder": folder["id"]},
                json={"ignore": [*missing, *lines]},
            )
        return folder

    def add_phone(self, library: Path, device_id: str, name: str | None = None) -> None:
        """Accept a phone and share the library with it."""
        device_id = normalize_device_id(device_id)
        if device_id == self.my_id():
            raise SyncthingError("That is this computer's own ID, not the phone's.")
        folder = self.ensure_folder(library)
        if device_id not in {d["deviceID"] for d in self._devices()}:
            dev = self._req("GET", "/rest/config/defaults/device")
            dev["deviceID"] = device_id
            dev["name"] = (name or "").strip() or "Phone"
            self._req("PUT", f"/rest/config/devices/{device_id}", json=dev)
        if device_id not in {d["deviceID"] for d in folder.get("devices", [])}:
            folder["devices"] = [*folder.get("devices", []), {"deviceID": device_id}]
            self._req("PUT", f"/rest/config/folders/{folder['id']}", json=folder)
        self._req("DELETE", "/rest/cluster/pending/devices", params={"device": device_id})

    def remove_phone(self, library: Path, device_id: str) -> None:
        folder = self.find_folder(library)
        if folder:
            folder["devices"] = [d for d in folder["devices"] if d["deviceID"] != device_id]
            self._req("PUT", f"/rest/config/folders/{folder['id']}", json=folder)


_ID = re.compile(r"[A-Z2-7]{7}(?:-[A-Z2-7]{7}){7}")


def normalize_device_id(text: str) -> str:
    """Accept an ID typed or pasted with spaces or in lower case."""
    cleaned = re.sub(r"[\s]", "", text or "").upper()
    if "-" not in cleaned and len(cleaned) == 56:
        cleaned = "-".join(cleaned[i : i + 7] for i in range(0, 56, 7))
    if not _ID.fullmatch(cleaned):
        raise SyncthingError(
            "That doesn't look like a Syncthing device ID (8 groups of 7 letters)."
        )
    return cleaned


def install_hint() -> str:
    if sys.platform == "darwin":
        return "brew install syncthing && brew services start syncthing"
    if sys.platform.startswith("win"):
        return "winget install Syncthing.Syncthing\n# or download it from syncthing.net/downloads"
    return (
        "# install the syncthing package from your distribution, then:\n"
        "systemctl --user enable --now syncthing"
    )
