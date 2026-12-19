import httpx
import pytest
from fastapi.testclient import TestClient

from trackdigger import phonesync
from trackdigger.phonesync import Syncthing, SyncthingError, normalize_device_id
from trackdigger.web.app import create_app

ME = "AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-AAAAAAA"
PHONE = "HHHHHHH-IIIIIII-JJJJJJJ-KKKKKKK-LLLLLLL-MMMMMMM-NNNNNNN-OOOOOOO"


class FakeSyncthing:
    """Just enough of Syncthing's REST API, keeping its config in memory."""

    def __init__(self):
        self.folders: list[dict] = []
        self.devices = [{"deviceID": ME, "name": "this computer"}]
        self.pending = {}
        self.ignores: list[str] = []
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "key"
        path, method = request.url.path, request.method
        self.calls.append(f"{method} {path}")
        body = request.content and __import__("json").loads(request.content)
        if path == "/rest/system/status":
            return httpx.Response(200, json={"myID": ME})
        if path == "/rest/config/folders":
            return httpx.Response(200, json=self.folders)
        if path.startswith("/rest/config/folders/") and method == "PUT":
            self.folders = [f for f in self.folders if f["id"] != body["id"]] + [body]
            return httpx.Response(200)
        if path == "/rest/config/defaults/folder":
            return httpx.Response(200, json={"id": "", "path": "~", "type": "sendreceive"})
        if path == "/rest/config/defaults/device":
            return httpx.Response(200, json={"deviceID": "", "addresses": ["dynamic"]})
        if path == "/rest/config/devices":
            return httpx.Response(200, json=self.devices)
        if path.startswith("/rest/config/devices/") and method == "PUT":
            self.devices.append(body)
            return httpx.Response(200)
        if path == "/rest/db/ignores" and method == "GET":
            return httpx.Response(200, json={"ignore": self.ignores})
        if path == "/rest/db/ignores" and method == "POST":
            self.ignores = body["ignore"]
            return httpx.Response(200)
        if path == "/rest/cluster/pending/devices" and method == "GET":
            return httpx.Response(200, json=self.pending)
        if path == "/rest/cluster/pending/devices" and method == "DELETE":
            self.pending.pop(request.url.params["device"], None)
            return httpx.Response(200)
        if path == "/rest/db/status":
            return httpx.Response(200, json={"state": "idle", "globalBytes": 5_000_000})
        if path == "/rest/system/connections":
            return httpx.Response(200, json={"connections": {PHONE: {"connected": True}}})
        if path == "/rest/db/completion":
            return httpx.Response(200, json={"completion": 62.4})
        return httpx.Response(404, text=path)


@pytest.fixture
def fake():
    return FakeSyncthing()


@pytest.fixture
def st(fake):
    return Syncthing("http://st.test", "key", transport=httpx.MockTransport(fake))


def test_ensure_folder_shares_the_library_send_only_without_private_data(st, fake, tmp_path):
    lib = tmp_path / "Music"
    st.ensure_folder(lib)
    [f] = fake.folders
    assert f["type"] == "sendonly" and f["path"] == str(lib) and f["devices"] == [{"deviceID": ME}]
    assert fake.ignores == ["/.trackdigger"]
    st.ensure_folder(lib)  # safe to repeat
    assert len(fake.folders) == 1 and fake.ignores == ["/.trackdigger"]


def test_a_folder_set_up_by_hand_is_adopted_and_made_send_only(st, fake, tmp_path):
    fake.folders = [
        {
            "id": "abcd-1234",
            "label": "x",
            "path": str(tmp_path),
            "type": "sendreceive",
            "devices": [],
        }
    ]
    st.ensure_folder(tmp_path)
    assert [f["id"] for f in fake.folders] == ["abcd-1234"]
    assert fake.folders[0]["type"] == "sendonly"


def test_accepting_a_phone_adds_the_device_and_shares_the_folder(st, fake, tmp_path):
    fake.pending = {PHONE: {"name": "Pixel", "address": "192.168.1.5"}}
    st.add_phone(tmp_path, PHONE.lower().replace("-", " "), "Pixel 8")
    assert [d["name"] for d in fake.devices] == ["this computer", "Pixel 8"]
    assert PHONE in [d["deviceID"] for d in fake.folders[0]["devices"]]
    assert fake.pending == {}
    status = st.status(tmp_path)
    assert status.folder_configured and status.folder_path_ok
    [phone] = status.phones
    assert phone.connected and phone.completion == 62.4


def test_a_bad_device_id_and_the_computers_own_id_are_refused(st, tmp_path):
    with pytest.raises(SyncthingError):
        normalize_device_id("not an id")
    with pytest.raises(SyncthingError):
        st.add_phone(tmp_path, ME)


def test_reads_the_api_key_from_syncthings_config(tmp_path):
    cfg = tmp_path / "config.xml"
    cfg.write_text(
        '<configuration><gui enabled="true" tls="false"><address>0.0.0.0:8384</address>'
        "<apikey>abc123</apikey></gui></configuration>"
    )
    assert phonesync.read_connection([cfg]) == ("http://127.0.0.1:8384", "abc123")
    assert phonesync.read_connection([tmp_path / "missing.xml"]) is None


def test_phone_page_without_syncthing_explains_how_to_install(engine, settings, monkeypatch):
    monkeypatch.setattr(phonesync, "read_connection", lambda paths=None: None)
    client = TestClient(create_app(settings, engine=engine))
    page = client.get("/phone").text
    assert "isn't installed" in page and "syncthing" in page


def test_phone_page_flow(engine, settings, st, fake):
    client = TestClient(create_app(settings, engine=engine, syncthing=st))
    assert "Share my library" in client.get("/phone").text
    client.post("/phone/setup", follow_redirects=False)
    fake.pending = {PHONE: {"name": "Pixel", "address": "tcp://1.2.3.4"}}
    page = client.get("/phone").text
    assert "wants to connect" in page and "<svg" in page
    r = client.post(
        "/phone/accept", data={"device_id": PHONE, "name": "Pixel"}, follow_redirects=False
    )
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert "62% synced" in client.get("/phone").text
    bad = client.post("/phone/accept", data={"device_id": "nope"}, follow_redirects=False)
    assert "error=" in bad.headers["location"]
