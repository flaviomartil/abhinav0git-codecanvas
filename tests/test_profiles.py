import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from codecanvas.config import load_config
from codecanvas.server import (
    State,
    clear_default_profile,
    delete_profile,
    list_profiles,
    make_handler,
    profile_file,
    read_default_profile,
    read_profile,
    rename_profile,
    set_default_profile,
    write_profile,
)

PROFILE = {
    "name": "My Layout",
    "version": 7,
    "mode": "folders",
    "frames": {"pkg.a": {"x": 10, "y": 20}, "pkg.gone": {"x": 0, "y": 0}},
}


def test_profile_file_slug(tmp_path):
    d = tmp_path / "profiles"
    assert profile_file(d, "  ") is None
    f = profile_file(d, "My Layout: v2!")
    assert f is not None and f.name == "my-layout-v2.json"


def test_profiles_round_trip_and_default(tmp_path):
    d = tmp_path / "profiles"
    assert list_profiles(d) == []
    assert read_profile(d, "My Layout") is None

    record = write_profile(d, "My Layout", PROFILE)
    assert record["name"] == "My Layout"
    assert record["frames"] == PROFILE["frames"]
    assert record["default"] is False
    assert (d / "my-layout.json").is_file()

    # Frames for deleted files are stored as-is; the viewer drops them.
    # Broken files and files without frames are skipped quietly.
    (d / "broken.json").write_text("{not json")
    (d / "frameless.json").write_text('{"name": "Nope"}')
    assert [p["name"] for p in list_profiles(d)] == ["My Layout"]

    assert set_default_profile(d, "My Layout")
    assert read_default_profile(d) == "My Layout"
    assert read_profile(d, "My Layout")["default"] is True
    assert read_profile(d, "default")["name"] == "My Layout"
    assert list_profiles(d)[0]["default"] is True

    renamed = rename_profile(d, "My Layout", "Renamed Layout")
    assert renamed["name"] == "Renamed Layout"
    assert read_profile(d, "My Layout") is None
    assert read_default_profile(d) == "Renamed Layout"
    assert (d / "renamed-layout.json").is_file()
    assert not (d / "my-layout.json").exists()

    clear_default_profile(d)
    assert read_default_profile(d) is None
    assert read_profile(d, "Renamed Layout")["default"] is False

    assert set_default_profile(d, "Renamed Layout")
    assert delete_profile(d, "Renamed Layout")
    assert read_default_profile(d) is None
    assert list_profiles(d) == []


def test_profile_write_rejects_bad_frames(tmp_path):
    d = tmp_path / "profiles"
    assert write_profile(d, "Bad", {"frames": "nope"}) is None
    assert write_profile(d, "Bad", {"frames": {"a": {"x": "1", "y": 2}}}) is not None
    assert read_profile(d, "Bad")["frames"] == {}


def test_profiles_http_api(tmp_path):
    (tmp_path / "mod.py").write_text("def f():\n    pass\n")
    state = State(load_config(tmp_path))
    assert state.profiles_dir == tmp_path / ".codecanvas" / "profiles"
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    def call(method, path, body=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(method, path, body=json.dumps(body) if body is not None else None,
                     headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        try:
            return res.status, (json.loads(raw) if raw else None)
        except ValueError:
            return res.status, raw.decode(errors="replace")

    try:
        status, body = call("GET", "/api/profiles")
        assert status == 200 and body == []

        status, _ = call("PUT", "/api/profiles/My%20Layout", PROFILE)
        assert status == 200
        saved = state.profiles_dir / "my-layout.json"
        assert json.loads(saved.read_text())["name"] == "My Layout"

        status, body = call("GET", "/api/profiles")
        assert status == 200 and [p["name"] for p in body] == ["My Layout"]

        status, body = call("GET", "/api/profiles/My%20Layout")
        assert status == 200 and body["frames"] == PROFILE["frames"]

        status, body = call("GET", "/api/profiles/missing")
        assert status == 404

        status, _ = call("POST", "/api/profiles/My%20Layout/default", {})
        assert status == 200
        status, body = call("GET", "/api/profiles")
        assert body[0]["default"] is True
        status, body = call("GET", "/api/profiles/default")
        assert status == 200 and body["name"] == "My Layout"

        status, _ = call("PATCH", "/api/profiles/My%20Layout", {"name": "Renamed"})
        assert status == 200
        assert (state.profiles_dir / "renamed.json").is_file()
        status, body = call("GET", "/api/profiles/default")
        assert body["name"] == "Renamed"

        status, _ = call("DELETE", "/api/profiles/Renamed/default")
        assert status == 200
        status, body = call("GET", "/api/profiles")
        assert body[0]["default"] is False

        status, _ = call("DELETE", "/api/profiles/Renamed")
        assert status == 200
        status, body = call("GET", "/api/profiles")
        assert body == []
    finally:
        server.shutdown()
        server.server_close()
