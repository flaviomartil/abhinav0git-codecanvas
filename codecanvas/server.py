from __future__ import annotations

import json
import mimetypes
import queue
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from urllib.parse import unquote, urlparse

from .config import Config
from .graph import Builder, diff, patch_is_empty

STATIC = Path(__file__).parent / "static"
HEARTBEAT_SECONDS = 15


class State:

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.builder = Builder(cfg)
        self.lock = threading.Lock()
        self.clients: list[queue.Queue] = []
        self.builder.scan()
        self.graph = self.builder.graph()
        self.graph_json = json.dumps(self.graph).encode()

    def rebuild(self) -> dict | None:
        with self.lock:
            changed = self.builder.scan()
            if not changed:
                return None
            new = self.builder.graph()
            patch = diff(self.graph, new)
            self.graph = new
            self.graph_json = json.dumps(new).encode()
        if patch_is_empty(patch) and not changed:
            return None
        patch["changed_files"] = changed
        payload = json.dumps(patch)
        for q in list(self.clients):
            q.put(payload)
        return patch

    @property
    def layout_path(self) -> Path:
        return self.cfg.state_dir / "layout.json"

    @property
    def stories_dir(self) -> Path:
        return self.cfg.state_dir / "stories"

    @property
    def profiles_dir(self) -> Path:
        return self.cfg.state_dir / "profiles"


def story_file(stories_dir: Path, title: str) -> Path | None:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80]
    return stories_dir / f"{slug}.json" if slug else None


def list_stories(stories_dir: Path) -> list[dict]:
    out = []
    for f in sorted(stories_dir.glob("*.json")) if stories_dir.is_dir() else []:
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("title"), str) and isinstance(data.get("steps"), list):
            out.append(data)
    return out


def _profile_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80]


def profile_file(profiles_dir: Path, name: str) -> Path | None:
    slug = _profile_slug(name)
    return profiles_dir / f"{slug}.json" if slug else None


def default_profile_path(profiles_dir: Path) -> Path:
    return profiles_dir / "default.txt"


def read_default_profile(profiles_dir: Path) -> str | None:
    try:
        name = default_profile_path(profiles_dir).read_text().strip()
    except OSError:
        return None
    if not name or profile_file(profiles_dir, name) is None:
        return None
    target = profile_file(profiles_dir, name)
    if target is not None and target.is_file():
        return name
    # The pointer may hold a slug while the stored display name differs.
    for path in sorted(profiles_dir.glob("*.json")) if profiles_dir.is_dir() else []:
        if path.stem == _profile_slug(name):
            record = _profile_record(profiles_dir, path, "")
            return record["name"] if record else None
    return None


def _clean_frames(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    frames = {}
    for frame_id, pos in raw.items():
        if not isinstance(pos, dict):
            continue
        x, y = pos.get("x"), pos.get("y")
        if isinstance(x, bool) or isinstance(y, bool):
            continue
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            frames[str(frame_id)] = {"x": x, "y": y}
    return frames


def _profile_record(profiles_dir: Path, path: Path, default_slug: str) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    frames = _clean_frames(data.get("frames"))
    if frames is None:
        return None
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        name = path.stem
    record = {k: v for k, v in data.items() if k not in ("name", "frames", "default")}
    return {
        "name": name,
        **record,
        "frames": frames,
        "default": bool(default_slug) and _profile_slug(name) == default_slug,
    }


def list_profiles(profiles_dir: Path) -> list[dict]:
    default_name = read_default_profile(profiles_dir)
    default_slug = _profile_slug(default_name) if default_name else ""
    out = []
    for path in sorted(profiles_dir.glob("*.json")) if profiles_dir.is_dir() else []:
        record = _profile_record(profiles_dir, path, default_slug)
        if record is not None:
            out.append(record)
    return out


def read_profile(profiles_dir: Path, name: str) -> dict | None:
    target = profile_file(profiles_dir, name)
    if target is None:
        return None
    if not target.is_file() and _profile_slug(name) == "default":
        default = read_default_profile(profiles_dir)
        return read_profile(profiles_dir, default) if default else None
    if not target.is_file():
        return None
    default_name = read_default_profile(profiles_dir)
    default_slug = _profile_slug(default_name) if default_name else ""
    return _profile_record(profiles_dir, target, default_slug)


def write_profile(profiles_dir: Path, name: str, data: object) -> dict | None:
    if not isinstance(data, dict):
        return None
    frames = _clean_frames(data.get("frames"))
    target = profile_file(profiles_dir, name)
    if frames is None or target is None:
        return None
    display = data.get("name")
    if not isinstance(display, str) or not display.strip():
        display = name.strip()
    stored = {k: v for k, v in data.items() if k not in ("name", "frames", "default")}
    stored = {"name": display, **stored, "frames": frames}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(stored, indent=2) + "\n")
    return read_profile(profiles_dir, display)


def set_default_profile(profiles_dir: Path, name: str) -> bool:
    record = read_profile(profiles_dir, name)
    if record is None:
        return False
    path = default_profile_path(profiles_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{record['name']}\n")
    return True


def clear_default_profile(profiles_dir: Path) -> None:
    default_profile_path(profiles_dir).unlink(missing_ok=True)


def delete_profile(profiles_dir: Path, name: str) -> bool:
    target = profile_file(profiles_dir, name)
    if target is None:
        return False
    default_name = read_default_profile(profiles_dir)
    if default_name and _profile_slug(default_name) == _profile_slug(name):
        clear_default_profile(profiles_dir)
    target.unlink(missing_ok=True)
    return True


def rename_profile(profiles_dir: Path, old_name: str, new_name: str) -> dict | None:
    old_file = profile_file(profiles_dir, old_name)
    new_file = profile_file(profiles_dir, new_name)
    if old_file is None or new_file is None or not new_name.strip():
        return None
    if not old_file.is_file():
        return None
    if new_file != old_file and new_file.exists():
        raise FileExistsError(new_name)
    record = read_profile(profiles_dir, old_name)
    if record is None:
        return None
    default_name = read_default_profile(profiles_dir)
    was_default = bool(default_name) and _profile_slug(default_name) == _profile_slug(old_name)
    written = write_profile(profiles_dir, new_name, {**record, "name": new_name.strip()})
    if new_file != old_file:
        old_file.unlink(missing_ok=True)
    if was_default and written is not None:
        set_default_profile(profiles_dir, new_name)
    return written


def make_handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            pass

        def send_bytes(self, body: bytes, ctype: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/graph":
                with state.lock:
                    body = state.graph_json
                self.send_bytes(body, "application/json")
            elif path == "/api/layout":
                body = state.layout_path.read_bytes() if state.layout_path.exists() else b"{}"
                self.send_bytes(body, "application/json")
            elif path == "/api/events":
                self.stream_events()
            elif path == "/api/stories":
                self.send_bytes(json.dumps(list_stories(state.stories_dir)).encode(), "application/json")
            elif path == "/api/profiles":
                self.send_bytes(json.dumps(list_profiles(state.profiles_dir)).encode(), "application/json")
            elif path.startswith("/api/profiles/"):
                self.get_profile()
            else:
                self.serve_static(path)

        def profile_target(self) -> tuple[str | None, str | None]:
            parts = urlparse(self.path).path.split("/")
            if len(parts) < 4 or parts[1:3] != ["api", "profiles"] or not parts[3]:
                return None, None
            action = unquote(parts[4]) if len(parts) > 4 and parts[4] else None
            return unquote(parts[3]), action

        def get_profile(self) -> None:
            name, action = self.profile_target()
            if name is None:
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            if action == "default":
                body = {"name": read_default_profile(state.profiles_dir)}
                self.send_bytes(json.dumps(body).encode(), "application/json")
                return
            if action is not None:
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            record = read_profile(state.profiles_dir, name)
            if record is None:
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            self.send_bytes(json.dumps(record).encode(), "application/json")

        def read_body_json(self) -> tuple[object, bool]:
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b""
            if not body:
                return {}, True
            try:
                return json.loads(body), True
            except ValueError:
                return None, False

        def write_profile_request(self) -> None:
            name, action = self.profile_target()
            if name is None:
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            data, ok = self.read_body_json()
            if not ok:
                self.send_bytes(b"bad json", "text/plain", HTTPStatus.BAD_REQUEST)
                return
            if action == "default":
                if set_default_profile(state.profiles_dir, name):
                    self.send_bytes(b"{}", "application/json")
                else:
                    self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            if action not in (None, "rename"):
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            new_name = data.get("name") if isinstance(data, dict) else None
            renaming = action == "rename" or (
                action is None
                and isinstance(data, dict)
                and "frames" not in data
                and isinstance(new_name, str)
                and bool(new_name.strip())
            )
            if renaming:
                if _profile_slug(name) == "default" and action is None and isinstance(new_name, str):
                    # PUT /api/profiles/default {"name": ...} sets the repo default.
                    if set_default_profile(state.profiles_dir, new_name):
                        self.send_bytes(b"{}", "application/json")
                    else:
                        self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                    return
                if not isinstance(new_name, str) or not new_name.strip():
                    self.send_bytes(b"bad profile", "text/plain", HTTPStatus.BAD_REQUEST)
                    return
                try:
                    record = rename_profile(state.profiles_dir, name, new_name)
                except FileExistsError:
                    self.send_bytes(b"profile exists", "text/plain", HTTPStatus.CONFLICT)
                    return
                if record is None:
                    if read_profile(state.profiles_dir, name) is None:
                        self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                    else:
                        self.send_bytes(b"bad profile", "text/plain", HTTPStatus.BAD_REQUEST)
                else:
                    self.send_bytes(b"{}", "application/json")
                return
            record = write_profile(state.profiles_dir, name, data)
            if record is None:
                self.send_bytes(b"bad profile", "text/plain", HTTPStatus.BAD_REQUEST)
                return
            self.send_bytes(b"{}", "application/json")

        def story_target(self) -> Path | None:
            path = urlparse(self.path).path
            if not path.startswith("/api/stories/"):
                return None
            return story_file(state.stories_dir, unquote(path[len("/api/stories/"):]))

        def do_DELETE(self) -> None:
            if urlparse(self.path).path.startswith("/api/profiles/"):
                name, action = self.profile_target()
                if name is None or action not in (None, "default"):
                    self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                    return
                if action == "default":
                    clear_default_profile(state.profiles_dir)
                else:
                    delete_profile(state.profiles_dir, name)
                self.send_bytes(b"{}", "application/json")
                return
            target = self.story_target()
            if target is None:
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            target.unlink(missing_ok=True)
            self.send_bytes(b"{}", "application/json")

        def do_POST(self) -> None:
            if urlparse(self.path).path.startswith("/api/profiles/"):
                self.write_profile_request()
                return
            self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)

        def do_PATCH(self) -> None:
            if urlparse(self.path).path.startswith("/api/profiles/"):
                self.write_profile_request()
                return
            self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)

        def do_PUT(self) -> None:
            if urlparse(self.path).path.startswith("/api/profiles/"):
                self.write_profile_request()
                return
            if urlparse(self.path).path.startswith("/api/stories/"):
                self.put_story()
                return
            if urlparse(self.path).path != "/api/layout":
                self.send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            try:
                json.loads(body)
            except ValueError:
                self.send_bytes(b"bad json", "text/plain", HTTPStatus.BAD_REQUEST)
                return
            state.layout_path.parent.mkdir(parents=True, exist_ok=True)
            state.layout_path.write_bytes(body)
            self.send_bytes(b"{}", "application/json")

        def put_story(self) -> None:
            target = self.story_target()
            length = int(self.headers.get("Content-Length", 0))
            try:
                data = json.loads(self.rfile.read(length))
            except ValueError:
                data = None
            if target is None or not isinstance(data, dict) or not isinstance(data.get("steps"), list):
                self.send_bytes(b"bad story", "text/plain", HTTPStatus.BAD_REQUEST)
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(data, indent=2) + "\n")
            self.send_bytes(b"{}", "application/json")

        def serve_static(self, path: str) -> None:
            rel = path.lstrip("/") or "index.html"
            target = (STATIC / rel).resolve()
            if not str(target).startswith(str(STATIC.resolve())) or not target.is_file():
                target = STATIC / "index.html"
            if not target.is_file():
                self.send_bytes(b"viewer not built: run `npm run build` in viewer/", "text/plain", 500)
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self.send_bytes(target.read_bytes(), ctype)

        def stream_events(self) -> None:
            q: queue.Queue = queue.Queue()
            state.clients.append(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(f"event: hello\ndata: {state.graph['version']}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        payload = q.get(timeout=HEARTBEAT_SECONDS)
                        self.wfile.write(f"event: patch\ndata: {payload}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                if q in state.clients:
                    state.clients.remove(q)

    return Handler


def serve(cfg: Config, host: str, port: int, watch: bool, open_browser: bool) -> int:
    sys.stdout.reconfigure(line_buffering=True)
    started = time.time()
    state = State(cfg)
    g = state.graph
    print(
        f"codecanvas: {len(g['files'])} files, {len(g['nodes'])} nodes, {len(g['edges'])} edges "
        f"in {time.time() - started:.1f}s"
    )
    observer = None
    if watch:
        from .watch import start_watcher

        def on_patch(patch: dict) -> None:
            added = len(patch["added_nodes"])
            removed = len(patch["removed_nodes"])
            changed = len(patch["changed_nodes"])
            print(f"  v{patch['version']}: {', '.join(patch['changed_files'][:3])} (+{added} -{removed} ~{changed} nodes)")

        observer = start_watcher(state, on_patch)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.daemon_threads = True
    url = f"http://{host}:{port}/"
    print(f"codecanvas: serving {cfg.root} at {url}" + (" (watching)" if watch else ""))
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if observer is not None:
            observer.stop()
    return 0
