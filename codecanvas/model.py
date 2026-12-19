from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Node:

    id: str
    kind: str
    name: str
    qualname: str
    file: str
    module: str
    parent: str | None
    line: int
    end_line: int
    signature: str = ""
    doc: str = ""
    source: str = ""
    tags: list[str] = field(default_factory=list)
    external: list[str] = field(default_factory=list)
    unresolved: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Ref:

    src: str
    kind: str
    parts: tuple[str, ...]
    line: int
    scope: str


@dataclass
class Scope:

    id: str
    kind: str
    parent: str | None
    defs: dict[str, str] = field(default_factory=dict)
    imports: dict[str, str] = field(default_factory=dict)
    locals: set[str] = field(default_factory=set)
    class_id: str | None = None
    self_name: str | None = None
    star_imports: list[str] = field(default_factory=list)
    param_types: dict[str, list[tuple[str, ...]]] = field(default_factory=dict)


@dataclass
class ClassInfo:

    id: str
    members: dict[str, str] = field(default_factory=dict)
    bases: list[Ref] = field(default_factory=list)


@dataclass
class FileFacts:

    path: str
    module: str
    lang: str
    hash: str
    lines: int
    nodes: list[Node] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    scopes: dict[str, Scope] = field(default_factory=dict)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    module_imports: list[str] = field(default_factory=list)
    error: str | None = None
