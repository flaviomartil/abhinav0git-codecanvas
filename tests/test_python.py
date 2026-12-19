import shutil
from pathlib import Path

import pytest

from codecanvas.config import load_config
from codecanvas.graph import Builder, diff

FIXTURE = Path(__file__).parent / "fixtures" / "samplepkg"


@pytest.fixture()
def repo(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / "samplepkg")
    return tmp_path


def build(root):
    builder = Builder(load_config(root))
    builder.scan()
    return builder, builder.graph()


def edges(graph):
    return {(e["source"], e["kind"], e["target"]) for e in graph["edges"]}


def node(graph, node_id):
    return next(n for n in graph["nodes"] if n["id"] == node_id)


def test_chunks(repo):
    _, g = build(repo)
    kinds = {n["id"]: n["kind"] for n in g["nodes"]}
    assert kinds["samplepkg.core"] == "module"
    assert kinds["samplepkg.core:<imports>"] == "imports"
    assert kinds["samplepkg.core:LIMIT"] == "constant"
    assert kinds["samplepkg.core:mode"] == "variable"
    assert kinds["samplepkg.core:compute"] == "function"
    assert kinds["samplepkg.core:Worker"] == "class"
    assert kinds["samplepkg.core:Worker.run"] == "method"
    assert kinds["samplepkg.core:<main>"] == "main"
    assert node(g, "samplepkg.core:compute")["doc"] == "Compute things."
    assert node(g, "samplepkg.core:Worker.run")["parent"] == "samplepkg.core:Worker"


def test_edges(repo):
    _, g = build(repo)
    e = edges(g)
    expected = {
        ("samplepkg.core:compute", "references", "samplepkg.core:LIMIT"),
        ("samplepkg.core:compute", "calls", "samplepkg.helpers:fmt"),
        ("samplepkg.core:compute", "calls", "samplepkg.helpers:double"),
        ("samplepkg.core:Worker", "inherits", "samplepkg.helpers:Base"),
        ("samplepkg.core:Worker.run", "calls", "samplepkg.core:Worker.prepare"),
        ("samplepkg.core:Worker.run", "calls", "samplepkg.helpers:Base.shared"),
        ("samplepkg.core:Worker.run", "calls", "samplepkg.core:compute"),
        ("samplepkg.core:uses_local_import", "calls", "samplepkg.sub.deep:deep_fn"),
        ("samplepkg.sub.deep:deep_fn", "calls", "samplepkg.core:compute"),
        ("samplepkg.sub.deep:deep_fn", "calls", "samplepkg.helpers:fmt"),
        ("samplepkg.helpers:fmt", "references", "samplepkg.helpers:SEP"),
        ("samplepkg.core:<main>", "calls", "samplepkg.core:compute"),
        ("samplepkg.core", "imports", "samplepkg.helpers"),
    }
    assert expected <= e
    assert ("samplepkg.core:Worker.prepare", "calls", "samplepkg.helpers:fmt") not in e
    assert ("samplepkg.core:mode", "references", "samplepkg.core:mode") not in e
    assert "os.getenv" in node(g, "samplepkg.core:mode")["external"]


def test_missing_and_entrypoint(repo):
    _, g = build(repo)
    assert ("samplepkg.core:broken", "calls", "missing:samplepkg.helpers.gone") in edges(g)
    assert "entrypoint" in node(g, "samplepkg.sub.deep:route")["tags"]


def test_incremental_new_file_and_delete(repo):
    builder, g1 = build(repo)
    (repo / "samplepkg" / "extra.py").write_text("from samplepkg.helpers import gone\n\ndef gone_user():\n    return gone()\n")
    (repo / "samplepkg" / "helpers.py").write_text((repo / "samplepkg" / "helpers.py").read_text() + "\n\ndef gone():\n    return 1\n")
    assert set(builder.scan()) == {"samplepkg/extra.py", "samplepkg/helpers.py"}
    g2 = builder.graph()
    e = edges(g2)
    assert ("samplepkg.core:broken", "calls", "samplepkg.helpers:gone") in e
    assert ("samplepkg.extra:gone_user", "calls", "samplepkg.helpers:gone") in e
    patch = diff(g1, g2)
    assert "missing:samplepkg.helpers.gone" in patch["removed_nodes"]
    assert any(n["id"] == "samplepkg.extra:gone_user" for n in patch["added_nodes"])

    (repo / "samplepkg" / "extra.py").unlink()
    assert builder.scan() == ["samplepkg/extra.py"]
    g3 = builder.graph()
    assert not any(n["file"] == "samplepkg/extra.py" for n in g3["nodes"])


def test_syntax_error_keeps_last_good_parse(repo):
    builder, _ = build(repo)
    path = repo / "samplepkg" / "helpers.py"
    path.write_text(path.read_text() + "\ndef oops(:\n")
    builder.scan()
    g = builder.graph()
    assert next(f for f in g["files"] if f["path"] == "samplepkg/helpers.py")["error"]
    assert any(n["id"] == "samplepkg.helpers:fmt" for n in g["nodes"])


def build_files(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return build(tmp_path)[1]


def test_param_type_annotations(tmp_path):
    g = build_files(
        tmp_path,
        {
            "engine.py": (
                "class Engine:\n"
                "    def start(self):\n"
                "        return 1\n"
                "\n"
                "    def stop(self):\n"
                "        return 2\n"
                "\n"
                "\n"
                "class Base:\n"
                "    def honk(self):\n"
                "        return 3\n"
                "\n"
                "\n"
                "class Sub(Base):\n"
                "    pass\n"
            ),
            "main.py": (
                "import engine\n"
                "from typing import Optional\n"
                "from engine import Engine, Sub\n"
                "\n"
                "\n"
                "class Local:\n"
                "    def ping(self):\n"
                "        return 0\n"
                "\n"
                "\n"
                "def drive(e: Engine):\n"
                "    return e.start()\n"
                "\n"
                "\n"
                "def drive_opt(e: Optional[Engine]):\n"
                "    return e.start()\n"
                "\n"
                "\n"
                "def drive_pipe(e: Engine | None):\n"
                "    return e.stop()\n"
                "\n"
                "\n"
                "def drive_dotted(e: engine.Engine):\n"
                "    return e.start()\n"
                "\n"
                "\n"
                "def drive_local(e: Local):\n"
                "    return e.ping()\n"
                "\n"
                "\n"
                "def drive_inherited(e: Sub):\n"
                "    return e.honk()\n"
                "\n"
                "\n"
                "class Car:\n"
                "    def drive(self, e: Engine):\n"
                "        return e.start()\n"
            ),
        },
    )
    e = edges(g)
    expected = {
        ("main:drive", "calls", "engine:Engine.start"),
        ("main:drive_opt", "calls", "engine:Engine.start"),
        ("main:drive_pipe", "calls", "engine:Engine.stop"),
        ("main:drive_dotted", "calls", "engine:Engine.start"),
        ("main:drive_local", "calls", "main:Local.ping"),
        ("main:drive_inherited", "calls", "engine:Base.honk"),
        ("main:Car.drive", "calls", "engine:Engine.start"),
    }
    assert expected <= e


def test_param_type_annotations_no_spurious_edge(tmp_path):
    g = build_files(
        tmp_path,
        {
            "engine.py": "class Engine:\n    def start(self):\n        return 1\n",
            "main.py": (
                "from engine import Engine\n"
                "\n"
                "\n"
                "def unknown(e: Unknown):\n"
                "    return e.start()\n"
                "\n"
                "\n"
                "def builtin(e: int):\n"
                "    return e.start()\n"
                "\n"
                "\n"
                "def unannotated(e):\n"
                "    return e.start()\n"
                "\n"
                "\n"
                "def missing_member(e: Engine):\n"
                "    return e.nope()\n"
            ),
        },
    )
    e = edges(g)
    for src in ("main:unknown", "main:builtin", "main:unannotated", "main:missing_member"):
        assert not any(s == src and t == "engine:Engine.start" for s, _, t in e)


def test_stories_round_trip(tmp_path):
    from codecanvas.server import list_stories, story_file

    d = tmp_path / "stories"
    assert list_stories(d) == []
    assert story_file(d, "  ") is None
    f = story_file(d, "Login flow: v2!")
    assert f is not None and f.name == "login-flow-v2.json"
    d.mkdir()
    f.write_text('{"title": "Login flow: v2!", "steps": [{"id": "a", "from": null, "line": 1, "depth": 0}]}')
    (d / "broken.json").write_text("{not json")
    assert [s["title"] for s in list_stories(d)] == ["Login flow: v2!"]
