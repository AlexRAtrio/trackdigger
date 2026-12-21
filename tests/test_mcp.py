import asyncio
from pathlib import Path

import pytest

from trackdigger import library, mcp_server
from trackdigger.mcp_server import LibraryTools, ToolError

URL = "https://yt.test/list=A"


@pytest.fixture
def tools(engine, settings):
    settings.auto_approve = 0.5
    engine.add_playlist(URL)
    engine.run()
    assert len(engine.state.tracks(status="written")) == 2
    # take the songs out of the playlist so that they can be deleted
    with engine.state.conn:
        engine.state.conn.execute("UPDATE playlist_items SET removed = 1")
    return LibraryTools(engine)


def test_reading_tools(tools):
    ov = tools.library_overview()
    assert ov["songs"] == 2 and ov["backups"] >= 1
    hits = tools.search_songs(query="plastic")
    assert hits["total"] == 1
    sid = hits["songs"][0]["id"]
    detail = tools.get_song(sid)
    assert detail["artist"] and detail["file"].endswith(".mp3")
    assert tools.list_artists()[0]["songs"] >= 1
    with pytest.raises(ToolError):
        tools.get_song("nope")


def test_find_problems_spots_placeholders_and_duplicates(tools, engine):
    a, b = engine.state.tracks(status="written")
    b.title, b.artist = "Pista 03", a.artist
    engine.state.save(b)
    found = tools.find_problems()
    assert found["placeholder_titles"]["count"] == 1
    a2 = engine.state.get(a.video_id)
    a2.title = a.title
    b.title = a.title
    engine.state.save(b)
    dup = tools.find_problems("duplicates")["duplicates"]
    assert len(dup) == 1 and len(dup[0]["songs"]) == 2
    with pytest.raises(ToolError):
        tools.find_problems("nonsense")


def test_edit_needs_a_plan_then_confirm_and_can_be_undone(tools, engine):
    t = engine.state.tracks(status="written")[0]
    old_file = Path(t.output_path)
    plan = tools.plan_edit_songs([{"id": t.video_id, "title": "New Name", "genre": "Jazz"}])
    assert plan["changes"][0]["after"] == {"title": "New Name", "genre": "Jazz"}
    assert old_file.exists()  # a plan changes nothing
    with pytest.raises(ToolError, match="confirm"):
        tools.apply_plan(plan["plan_id"])
    res = tools.apply_plan(plan["plan_id"], confirm=True)
    new = engine.state.get(t.video_id)
    assert new.title == "New Name" and new.genre == "Jazz"
    assert Path(new.output_path).exists() and not old_file.exists()
    with pytest.raises(ToolError):  # a plan can be applied only once
        tools.apply_plan(plan["plan_id"], confirm=True)
    tools.undo(res["undo_id"])
    back = engine.state.get(t.video_id)
    assert back.title == t.title and Path(back.output_path).exists()
    with pytest.raises(ToolError, match="Already"):
        tools.undo(res["undo_id"])


def test_bad_edits_are_refused(tools, engine):
    t = engine.state.tracks(status="written")[0]
    with pytest.raises(ToolError, match="cannot be edited"):
        tools.plan_edit_songs([{"id": t.video_id, "output_path": "/etc/passwd"}])
    with pytest.raises(ToolError, match="Unknown genre"):
        tools.plan_edit_songs([{"id": t.video_id, "genre": "Polka"}])
    assert tools.plan_edit_songs([{"id": t.video_id, "title": t.title}])["plan_id"] is None


def test_merge_artists_plan(tools, engine):
    a, b = engine.state.tracks(status="written")
    plan = tools.plan_merge_artists([b.artist], a.artist)
    assert plan["songs_affected"] == 1
    tools.apply_plan(plan["plan_id"], confirm=True)
    assert engine.state.get(b.video_id).artist == a.artist


def test_delete_goes_to_trash_and_can_be_restored(tools, engine):
    t = engine.state.tracks(status="written")[0]
    f = Path(t.output_path)
    plan = tools.plan_delete_songs([t.video_id], "test")
    res = tools.apply_plan(plan["plan_id"], confirm=True)
    assert not f.exists() and Path(res["trash"]).exists()
    with pytest.raises(KeyError):
        engine.state.get(t.video_id)
    tools.undo(res["undo_id"])
    assert f.exists() and engine.state.get(t.video_id).status == "written"


def test_undo_finds_a_free_name_when_another_song_took_the_old_one(tools, engine):
    a, b = engine.state.tracks(status="written")
    old = Path(a.output_path)
    res = tools.apply_plan(tools.plan_delete_songs([a.video_id])["plan_id"], confirm=True)
    old.parent.mkdir(parents=True, exist_ok=True)
    Path(b.output_path).rename(old)  # the copy that was kept now has the name
    b.output_path = str(old)
    engine.state.save(b)
    assert tools.undo(res["undo_id"]) == {"restored": 1}
    back = Path(engine.state.get(a.video_id).output_path)
    assert back != old and back.exists() and old.exists()
    assert library.read_video_id(back) == a.video_id
    assert library.read_video_id(old) == b.video_id


def test_undo_says_when_a_file_is_no_longer_in_the_trash(tools, engine):
    t = engine.state.tracks(status="written")[0]
    res = tools.apply_plan(tools.plan_delete_songs([t.video_id])["plan_id"], confirm=True)
    for f in Path(res["trash"]).rglob("*.mp3"):
        f.unlink()
    result = tools.undo(res["undo_id"])
    assert result["restored"] == 0 and len(result["not_in_the_trash"]) == 1
    with pytest.raises(KeyError):
        engine.state.get(t.video_id)


def test_songs_still_in_a_playlist_are_not_deleted(engine, settings):
    settings.auto_approve = 0.5
    engine.add_playlist(URL)
    engine.run()
    t = LibraryTools(engine)
    sid = engine.state.tracks(status="written")[0].video_id
    plan = t.plan_delete_songs([sid])
    assert plan["plan_id"] is None and plan["refused"]


def test_a_playlist_song_can_be_trashed_and_skipped_and_restored(engine, settings):
    settings.auto_approve = 0.5
    engine.add_playlist(URL)
    engine.run()
    t = LibraryTools(engine)
    song = engine.state.tracks(status="written")[0]
    f = Path(song.output_path)
    plan = t.plan_delete_songs([song.video_id], "talking", skip_in_playlist=True)
    res = t.apply_plan(plan["plan_id"], confirm=True)
    kept = engine.state.get(song.video_id)
    assert kept.status == "skipped" and not f.exists() and Path(res["trash"]).exists()
    t.undo(res["undo_id"])
    assert f.exists() and engine.state.get(song.video_id).status == "written"


def test_server_exposes_only_reading_tools_when_read_only(engine):
    async def names(read_only):
        server = mcp_server.build_server(engine, read_only=read_only)
        return {t.name for t in await server.list_tools()}

    ro = asyncio.run(names(True))
    full = asyncio.run(names(False))
    assert ro == set(mcp_server.READ_TOOLS)
    assert {"apply_plan", "plan_edit_songs", "undo", "start_sync"} <= full
    assert not any("credential" in n or "env" in n.split("_") for n in full)


def test_the_web_ui_also_serves_the_mcp_tools(settings, engine):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    app = create_app(settings, engine=engine, with_mcp=True)
    headers = {"Accept": "application/json, text/event-stream", "Host": "127.0.0.1:8765"}
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.post("/mcp", json=init, headers=headers)
        assert r.status_code == 200, r.text
        assert "trackdigger" in r.text
        assert c.get("/").status_code == 200  # the UI still works next to it


def test_from_outside_only_the_secret_mcp_link_answers(settings, engine):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    settings.mcp_token = "s3cret"
    app = create_app(settings, engine=engine, with_mcp=True)
    accept = {"Accept": "application/json, text/event-stream"}
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    funnel = {**accept, "Host": "alex-mac.tail1234.ts.net", "X-Forwarded-For": "34.1.2.3"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/mcp/s3cret", json=init, headers=funnel).status_code == 200
        assert c.post("/mcp", json=init, headers=funnel).status_code == 404
        assert c.post("/mcp/wrong", json=init, headers=funnel).status_code == 404
        # whether the tunnel strips its mount path or not, the link still works
        assert c.post("/mcp/s3cret/mcp/s3cret/", json=init, headers=funnel).status_code == 200
        assert c.get("/", headers=funnel).status_code == 404
        assert c.get("/settings", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 404
        # a web page that renames itself to 127.0.0.1 (DNS rebinding) still names its own host
        assert (
            c.post("/mcp", json=init, headers={**accept, "Host": "evil.example"}).status_code == 404
        )
        page = c.get("/settings")
        assert page.status_code == 200 and "/mcp/s3cret" in page.text
        assert (
            "tailscale funnel --bg --set-path /mcp/s3cret http://127.0.0.1:8765/mcp/s3cret"
            in page.text
        )
        assert c.post("/mcp/s3cret", json=init, headers=accept).status_code == 200


def test_phone_reports_arrive_through_the_tunnel_and_show_up(settings, engine):
    from fastapi.testclient import TestClient

    from trackdigger.mcp_server import LibraryTools
    from trackdigger.web.app import create_app

    settings.mcp_token = "s3cret"
    app = create_app(settings, engine=engine, with_mcp=True)
    funnel = {"Host": "alex-mac.tail1234.ts.net", "X-Forwarded-For": "34.1.2.3"}
    report = {
        "id": "r1",
        "text": "Shuffle repeats songs",
        "at": "2026-12-20T13:00:00+01:00",
        "context": {"screen": "Album", "song": "Toes", "app": "0.2.0"},
    }
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/mcp/s3cret/report", json=report, headers=funnel).status_code == 200
        # sent twice (the phone retries): stored once
        assert (
            c.post("/mcp/s3cret/mcp/s3cret/report", json=report, headers=funnel).status_code == 200
        )
        assert c.post("/mcp/wrong/report", json=report, headers=funnel).status_code == 404
        page = c.get("/phone").text
        assert "Shuffle repeats songs" in page and "Toes" in page
        found = LibraryTools(engine).phone_reports()
        assert len(found) == 1 and found[0]["context"]["screen"] == "Album"
        rid = found[0]["id"]
        assert c.post(f"/phone/reports/{rid}", data={"status": "done"}).status_code == 200
        assert LibraryTools(engine).phone_reports() == []


def test_send_to_review_from_the_phone(tools, settings, engine):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    settings.mcp_token = "s3cret"
    app = create_app(settings, engine=engine, with_mcp=True)
    funnel = {"Host": "alex-mac.tail1234.ts.net", "X-Forwarded-For": "34.1.2.3"}
    song = engine.state.tracks(status="written")[0]
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.post(
            "/mcp/s3cret/report", json={"kind": "review", "song": song.video_id}, headers=funnel
        )
        assert r.json() == {"ok": True, "found": True}
        assert engine.state.get(song.video_id).status == "review"
        gone = c.post("/mcp/s3cret/report", json={"kind": "review", "song": "x"}, headers=funnel)
        assert gone.json()["found"] is False
        assert LibraryTools(engine).phone_reports() == []  # not stored as a problem report
