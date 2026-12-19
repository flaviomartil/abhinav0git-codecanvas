from __future__ import annotations

import ast
import builtins
import hashlib
import re
from collections import Counter
from fnmatch import fnmatch

from ..config import Config
from ..model import ClassInfo, FileFacts, Node, Ref, Scope

BUILTINS = set(dir(builtins))
CONSTANT_RE = re.compile(r"_*[A-Z][A-Z0-9_]*")
MAX_IMPORT_DEPTH = 12
MAX_EXTERNAL = 40


def module_name(rel: str, source_roots: list[str]) -> str:
    path = rel[:-3] if rel.endswith(".py") else rel
    roots = sorted((r.removeprefix("./").rstrip("/") for r in source_roots), key=len, reverse=True)
    for root in roots:
        if root in ("", "."):
            break
        if path.startswith(root + "/"):
            path = path[len(root) + 1 :]
            break
    name = path.replace("/", ".")
    if name == "__init__":
        return "__root__"
    return name.removesuffix(".__init__")


def dotted(expr: ast.AST) -> list[str] | None:
    parts = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name):
        parts.append(expr.id)
        return parts[::-1]
    return None


def _annotation_parts(node: ast.AST) -> list[tuple[str, ...]]:
    """Dotted class names a parameter annotation may refer to.

    Unwraps Optional/Union/Annotated, ``X | Y`` unions and quoted
    annotations, dropping ``None``. ``Engine[int]`` yields ``Engine``.
    """
    out: list[tuple[str, ...]] = []

    def add(parts: tuple[str, ...]) -> None:
        if parts and parts[-1] not in ("None", "NoneType") and parts not in out:
            out.append(parts)

    def visit(expr: ast.AST) -> None:
        if isinstance(expr, ast.Constant):
            if isinstance(expr.value, str):
                try:
                    parsed = ast.parse(expr.value.strip(), mode="eval")
                except (SyntaxError, ValueError):
                    return
                visit(parsed.body)
            return
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            visit(expr.left)
            visit(expr.right)
            return
        if isinstance(expr, (ast.Tuple, ast.List)):
            for elt in expr.elts:
                visit(elt)
            return
        if isinstance(expr, ast.Subscript):
            base = dotted(expr.value)
            base_name = base[-1] if base else ""
            if base_name in ("Optional", "Union"):
                visit(expr.slice)
            elif base_name == "Annotated":
                elts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
                if elts:
                    visit(elts[0])
            elif base:
                add(tuple(base))
            else:
                visit(expr.slice)
            return
        parts = dotted(expr)
        if parts:
            add(tuple(parts))

    visit(node)
    return out


def _is_main_guard(stmt: ast.If) -> bool:
    test = stmt.test
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)):
        return False
    sides = [test.left, test.comparators[0]]
    has_name = any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
    has_main = any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)
    return has_name and has_main


def _assigned_names(target: ast.AST) -> list[str] | None:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names = []
        for elt in target.elts:
            sub = _assigned_names(elt.value if isinstance(elt, ast.Starred) else elt)
            if sub is None:
                return None
            names.extend(sub)
        return names
    return None


class _LocalCollector(ast.NodeVisitor):

    def __init__(self) -> None:
        self.stored: set[str] = set()
        self.declared_outer: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.stored.add(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        self.declared_outer.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.declared_outer.update(node.names)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.stored.add(node.name)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        pass

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        pass

    def visit_Lambda(self, node: ast.Lambda) -> None:
        pass


class _BodyWalker(ast.NodeVisitor):

    def __init__(self, ex: "_FileExtractor", src: str, scope: Scope) -> None:
        self.ex = ex
        self.src = src
        self.scope = scope

    def add(self, kind: str, parts: list[str], line: int) -> None:
        self.ex.facts.refs.append(Ref(self.src, kind, tuple(parts), line, self.scope.id))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.ex.func(node, self.scope, parent=self.src, class_id=None)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.ex.cls(node, self.scope, parent=self.src)

    def visit_Import(self, node: ast.Import) -> None:
        self.ex.imp(node, self.scope)

    visit_ImportFrom = visit_Import

    def visit_Call(self, node: ast.Call) -> None:
        parts = dotted(node.func)
        if parts:
            self.add("call", parts, node.lineno)
        else:
            self.visit(node.func)
        for arg in node.args:
            self.visit(arg)
        for kw in node.keywords:
            self.visit(kw.value)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.add("ref", [node.id], node.lineno)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if not isinstance(node.ctx, ast.Load):
            return
        parts = dotted(node)
        if parts:
            self.add("ref", parts, node.lineno)
        else:
            self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)

    def visit_arg(self, node: ast.arg) -> None:
        pass


class _FileExtractor:

    def __init__(self, rel: str, text: str, module: str, cfg: Config) -> None:
        self.rel = rel
        self.text = text
        self.cfg = cfg
        self.lines = text.splitlines()
        self.module = module
        self.is_pkg = rel.endswith("__init__.py")
        self.package = module if self.is_pkg else module.rpartition(".")[0]
        self.facts = FileFacts(
            path=rel,
            module=module,
            lang="python",
            hash=hashlib.sha1(text.encode()).hexdigest(),
            lines=len(self.lines),
        )
        self.import_stmts: list[ast.stmt] = []


    def segment(self, start: int, end: int) -> str:
        return "\n".join(self.lines[start - 1 : end])

    def unique_id(self, base: str) -> str:
        ids = {n.id for n in self.facts.nodes}
        if base not in ids:
            return base
        n = 2
        while f"{base}#{n}" in ids:
            n += 1
        return f"{base}#{n}"

    def qual_of(self, parent: str) -> str:
        if parent == self.module:
            return ""
        return parent.split(":", 1)[1].split("#")[0] + "."

    def add_node(self, **kw) -> Node:
        node = Node(file=self.rel, module=self.module, **kw)
        self.facts.nodes.append(node)
        return node

    def walk(self, tree: ast.AST | list, src: str, scope: Scope) -> None:
        walker = _BodyWalker(self, src, scope)
        for item in tree if isinstance(tree, list) else [tree]:
            walker.visit(item)


    def run(self) -> FileFacts:
        mod = self.add_node(
            id=self.module,
            kind="module",
            name=self.rel.rsplit("/", 1)[-1],
            qualname=self.module,
            parent=None,
            line=1,
            end_line=max(1, len(self.lines)),
        )
        mscope = Scope(id=self.module, kind="module", parent=None)
        self.facts.scopes[self.module] = mscope
        try:
            tree = ast.parse(self.text, filename=self.rel)
        except (SyntaxError, ValueError) as exc:
            self.facts.error = f"{type(exc).__name__}: {exc}"
            return self.facts
        mod.doc = ast.get_docstring(tree) or ""
        self.module_body(tree.body, mscope)
        if self.import_stmts:
            start = self.import_stmts[0].lineno
            end = max(s.end_lineno or s.lineno for s in self.import_stmts)
            self.add_node(
                id=f"{self.module}:<imports>",
                kind="imports",
                name="imports",
                qualname="<imports>",
                parent=self.module,
                line=start,
                end_line=end,
                source="\n".join(self.segment(s.lineno, s.end_lineno or s.lineno) for s in self.import_stmts),
            )
        return self.facts


    def module_body(self, stmts: list[ast.stmt], scope: Scope) -> None:
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.func(st, scope, parent=self.module, class_id=None)
            elif isinstance(st, ast.ClassDef):
                self.cls(st, scope, parent=self.module)
            elif isinstance(st, (ast.Import, ast.ImportFrom)):
                self.imp(st, scope)
                self.import_stmts.append(st)
            elif isinstance(st, (ast.Assign, ast.AnnAssign)) and self.assign(st, scope):
                pass
            elif isinstance(st, ast.If) and _is_main_guard(st):
                main = self.add_node(
                    id=self.unique_id(f"{self.module}:<main>"),
                    kind="main",
                    name="__main__",
                    qualname="<main>",
                    parent=self.module,
                    line=st.lineno,
                    end_line=st.end_lineno or st.lineno,
                    source=self.segment(st.lineno, st.end_lineno or st.lineno),
                    tags=["entrypoint"],
                )
                self.walk(st.body, main.id, scope)
                self.module_body(st.orelse, scope)
            elif isinstance(st, ast.If):
                self.walk(st.test, self.module, scope)
                self.module_body(st.body, scope)
                self.module_body(st.orelse, scope)
            elif isinstance(st, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                self.module_body(st.body, scope)
                for handler in st.handlers:
                    if handler.type is not None:
                        self.walk(handler.type, self.module, scope)
                    if handler.name:
                        scope.locals.add(handler.name)
                    self.module_body(handler.body, scope)
                self.module_body(st.orelse, scope)
                self.module_body(st.finalbody, scope)
            else:
                collector = _LocalCollector()
                collector.visit(st)
                scope.locals |= collector.stored
                self.walk(st, self.module, scope)

    def assign(self, st: ast.Assign | ast.AnnAssign, scope: Scope) -> bool:
        targets = st.targets if isinstance(st, ast.Assign) else [st.target]
        names: list[str] = []
        for t in targets:
            sub = _assigned_names(t)
            if sub is None:
                return False
            names.extend(sub)
        if isinstance(st, ast.AnnAssign) and st.value is None:
            scope.locals.update(names)
            return True
        src_id = None
        end = st.end_lineno or st.lineno
        for name in names:
            if name.startswith("__") and name.endswith("__"):
                scope.locals.add(name)
                continue
            node_id = f"{self.module}:{name}"
            if name in scope.defs:
                src_id = src_id or scope.defs[name]
                continue
            sig = name
            if isinstance(st, ast.AnnAssign):
                sig = f"{name}: {ast.unparse(st.annotation)}"
            self.add_node(
                id=node_id,
                kind="constant" if CONSTANT_RE.fullmatch(name) else "variable",
                name=name,
                qualname=name,
                parent=self.module,
                line=st.lineno,
                end_line=end,
                signature=sig,
                source=self.segment(st.lineno, end),
            )
            scope.defs[name] = node_id
            src_id = src_id or node_id
        if st.value is not None:
            self.walk(st.value, src_id or self.module, scope)
        return True


    def _decorator_name(self, dec: ast.expr) -> str:
        target = dec.func if isinstance(dec, ast.Call) else dec
        parts = dotted(target)
        return ".".join(parts) if parts else ""

    def _decorators(self, decs: list[ast.expr], node_id: str, scope: Scope) -> None:
        walker = _BodyWalker(self, node_id, scope)
        for dec in decs:
            target = dec.func if isinstance(dec, ast.Call) else dec
            parts = dotted(target)
            if parts:
                walker.add("decorator", parts, dec.lineno)
            else:
                walker.visit(target)
            if isinstance(dec, ast.Call):
                for arg in dec.args:
                    walker.visit(arg)
                for kw in dec.keywords:
                    walker.visit(kw.value)

    def func(self, st: ast.FunctionDef | ast.AsyncFunctionDef, scope: Scope, parent: str, class_id: str | None) -> str:
        qual = self.qual_of(parent) + st.name
        node_id = self.unique_id(f"{self.module}:{qual}")
        start = min([d.lineno for d in st.decorator_list] + [st.lineno])
        end = st.end_lineno or st.lineno
        is_async = isinstance(st, ast.AsyncFunctionDef)
        sig = f"{'async ' if is_async else ''}def {st.name}({ast.unparse(st.args)})"
        if st.returns is not None:
            sig += f" -> {ast.unparse(st.returns)}"
        dec_names = [self._decorator_name(d) for d in st.decorator_list]
        tags = ["async"] if is_async else []
        for special in ("staticmethod", "classmethod", "property"):
            if special in dec_names:
                tags.append(special)
        if any(fnmatch(d, pat) for d in dec_names if d for pat in self.cfg.entrypoint_decorators):
            tags.append("entrypoint")
        if st.name.startswith("test_") or st.name.startswith("test"):
            if self.rel.rsplit("/", 1)[-1].startswith("test"):
                tags.append("test")
        self.add_node(
            id=node_id,
            kind="method" if class_id and parent == class_id else "function",
            name=st.name,
            qualname=qual,
            parent=parent,
            line=start,
            end_line=end,
            signature=sig,
            doc=ast.get_docstring(st) or "",
            source=self.segment(start, end),
            tags=tags,
        )
        scope.defs[st.name] = node_id

        self._decorators(st.decorator_list, node_id, scope)
        defaults = list(st.args.defaults) + [d for d in st.args.kw_defaults if d is not None]
        self.walk(defaults, node_id, scope)

        fscope = Scope(id=node_id, kind="function", parent=scope.id)
        params = st.args.posonlyargs + st.args.args + st.args.kwonlyargs
        if st.args.vararg:
            params.append(st.args.vararg)
        if st.args.kwarg:
            params.append(st.args.kwarg)
        fscope.locals.update(p.arg for p in params)
        for p in st.args.posonlyargs + st.args.args + st.args.kwonlyargs:
            if p.annotation is not None:
                candidates = _annotation_parts(p.annotation)
                if candidates:
                    fscope.param_types[p.arg] = candidates
        if class_id and parent == class_id and "staticmethod" not in tags:
            positional = st.args.posonlyargs + st.args.args
            if positional:
                fscope.class_id = class_id
                fscope.self_name = positional[0].arg
        collector = _LocalCollector()
        for stmt in st.body:
            collector.visit(stmt)
        fscope.locals |= collector.stored - collector.declared_outer
        self.facts.scopes[node_id] = fscope
        self.walk(st.body, node_id, fscope)
        return node_id

    def cls(self, st: ast.ClassDef, scope: Scope, parent: str) -> str:
        qual = self.qual_of(parent) + st.name
        node_id = self.unique_id(f"{self.module}:{qual}")
        start = min([d.lineno for d in st.decorator_list] + [st.lineno])
        end = st.end_lineno or st.lineno
        bases = [ast.unparse(b) for b in st.bases] + [ast.unparse(k) for k in st.keywords]
        dec_names = [self._decorator_name(d) for d in st.decorator_list]
        tags = []
        if any(fnmatch(d, pat) for d in dec_names if d for pat in self.cfg.entrypoint_decorators):
            tags.append("entrypoint")
        self.add_node(
            id=node_id,
            kind="class",
            name=st.name,
            qualname=qual,
            parent=parent,
            line=start,
            end_line=end,
            signature=f"class {st.name}({', '.join(bases)})" if bases else f"class {st.name}",
            doc=ast.get_docstring(st) or "",
            source=self.segment(start, end),
            tags=tags,
        )
        scope.defs[st.name] = node_id
        self._decorators(st.decorator_list, node_id, scope)

        info = ClassInfo(id=node_id)
        for base in st.bases:
            parts = dotted(base.value if isinstance(base, ast.Subscript) else base)
            if parts:
                ref = Ref(node_id, "base", tuple(parts), base.lineno, scope.id)
                info.bases.append(ref)
                self.facts.refs.append(ref)
            else:
                self.walk(base, node_id, scope)
        for kw in st.keywords:
            self.walk(kw.value, node_id, scope)
        self.facts.classes[node_id] = info

        cscope = Scope(id=node_id, kind="class", parent=scope.id, class_id=node_id)
        self.facts.scopes[node_id] = cscope
        for stmt in st.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                info.members[stmt.name] = self.func(stmt, cscope, parent=node_id, class_id=node_id)
            elif isinstance(stmt, ast.ClassDef):
                info.members[stmt.name] = self.cls(stmt, cscope, parent=node_id)
            else:
                collector = _LocalCollector()
                collector.visit(stmt)
                cscope.locals |= collector.stored
                self.walk(stmt, node_id, cscope)
        return node_id

    def imp(self, st: ast.Import | ast.ImportFrom, scope: Scope) -> None:
        if isinstance(st, ast.Import):
            for alias in st.names:
                if alias.asname:
                    scope.imports[alias.asname] = alias.name
                else:
                    top = alias.name.split(".")[0]
                    scope.imports[top] = top
                self.facts.module_imports.append(alias.name)
            return
        if st.level:
            pkg = self.package.split(".") if self.package else []
            if st.level > 1:
                pkg = pkg[: len(pkg) - (st.level - 1)]
            base = ".".join(pkg + ([st.module] if st.module else []))
        else:
            base = st.module or ""
        for alias in st.names:
            if alias.name == "*":
                scope.star_imports.append(base)
                self.facts.module_imports.append(base)
                continue
            full = f"{base}.{alias.name}" if base else alias.name
            scope.imports[alias.asname or alias.name] = full
            self.facts.module_imports.append(full)


class _Resolver:

    def __init__(self, facts: list[FileFacts]) -> None:
        self.modules = {f.module: f for f in facts}
        self.scopes: dict[str, Scope] = {}
        self.classes: dict[str, ClassInfo] = {}
        self.nodes: dict[str, Node] = {}
        for f in facts:
            self.scopes.update(f.scopes)
            self.classes.update(f.classes)
            self.nodes.update((n.id, n) for n in f.nodes)
        self.top_packages = {m.split(".")[0] for m in self.modules}
        self.edges: dict[str, dict] = {}
        self.missing: dict[str, dict] = {}
        self.external: dict[str, list[str]] = {}
        self.unresolved: Counter = Counter()
        self.stats: Counter = Counter()
        self._bases: dict[str, list[str]] = {}


    def resolve_path(self, parts: list[str], depth: int = 0) -> tuple[str, str | None]:
        if depth > MAX_IMPORT_DEPTH or not parts or not parts[0]:
            return "unknown", None
        for i in range(len(parts), 0, -1):
            mod = ".".join(parts[:i])
            if mod in self.modules:
                rest = parts[i:]
                if not rest:
                    return "module", mod
                return self.resolve_in_module(self.modules[mod], rest, depth)
        fq = ".".join(parts)
        if parts[0] in self.top_packages:
            return "missing", fq
        return "external", fq

    def resolve_in_module(self, f: FileFacts, rest: list[str], depth: int) -> tuple[str, str | None]:
        scope = self.scopes[f.module]
        name = rest[0]
        if name in scope.defs:
            return self.descend(scope.defs[name], rest[1:])
        if name in scope.imports:
            return self.resolve_path(scope.imports[name].split(".") + rest[1:], depth + 1)
        for star in scope.star_imports:
            status, target = self.resolve_path(star.split(".") + rest, depth + 1)
            if status in ("exact", "module"):
                return status, target
        if name in scope.locals or f.error:
            return "unknown", None
        return "missing", f"{f.module}.{'.'.join(rest)}"

    def descend(self, node_id: str, rest: list[str] | tuple[str, ...]) -> tuple[str, str]:
        current = node_id
        for attr in rest:
            if self.nodes[current].kind != "class":
                break
            member = self.class_member(current, attr)
            if member is None:
                break
            current = member
        return "exact", current

    def class_bases(self, class_id: str) -> list[str]:
        if class_id not in self._bases:
            self._bases[class_id] = []
            found = []
            for ref in self.classes[class_id].bases:
                status, target = self.resolve_ref(ref)
                if status == "exact" and self.nodes[target].kind == "class":
                    found.append(target)
            self._bases[class_id] = found
        return self._bases[class_id]

    def class_member(self, class_id: str, name: str, seen: set[str] | None = None) -> str | None:
        info = self.classes.get(class_id)
        if info is None:
            return None
        if name in info.members:
            return info.members[name]
        seen = seen or set()
        seen.add(class_id)
        for base in self.class_bases(class_id):
            if base in seen:
                continue
            found = self.class_member(base, name, seen)
            if found:
                return found
        return None

    def resolve_ref(self, ref: Ref, _allow_param_types: bool = True) -> tuple[str, str | None]:
        parts = list(ref.parts)
        first = parts[0]
        scope = self.scopes.get(ref.scope)
        passed_function = False
        while scope is not None:
            if scope.kind == "class" and passed_function:
                scope = self.scopes.get(scope.parent) if scope.parent else None
                continue
            if scope.self_name and first == scope.self_name and scope.class_id:
                if len(parts) == 1:
                    return "local", None
                member = self.class_member(scope.class_id, parts[1])
                if member:
                    return self.descend(member, parts[2:])
                return "self_attr", None
            if first in scope.defs:
                return self.descend(scope.defs[first], parts[1:])
            if first in scope.imports:
                return self.resolve_path(scope.imports[first].split(".") + parts[1:])
            if _allow_param_types and first in scope.param_types:
                if len(parts) == 1:
                    return "local", None
                saw_class = False
                ann_scope = scope.parent or scope.id
                for cand in scope.param_types[first]:
                    cand_ref = Ref(ref.src, ref.kind, cand, ref.line, ann_scope)
                    status, target = self.resolve_ref(cand_ref, _allow_param_types=False)
                    if status != "exact" or target is None or self.nodes[target].kind != "class":
                        continue
                    saw_class = True
                    member = self.class_member(target, parts[1])
                    if member:
                        return self.descend(member, parts[2:])
                return ("unknown", None) if saw_class else ("local", None)
            if first in scope.locals:
                return "local", None
            if scope.kind == "module":
                for star in scope.star_imports:
                    status, target = self.resolve_path(star.split(".") + parts)
                    if status in ("exact", "module"):
                        return status, target
            if scope.kind == "function":
                passed_function = True
            scope = self.scopes.get(scope.parent) if scope.parent else None
        if first in BUILTINS:
            return "builtin", None
        return "unknown", None


    def add_edge(self, src: str, target: str, kind: str, line: int, resolution: str) -> None:
        key = f"{kind}|{src}|{target}"
        edge = self.edges.get(key)
        if edge is None:
            edge = self.edges[key] = {
                "id": key,
                "source": src,
                "target": target,
                "kind": kind,
                "lines": [],
                "resolution": resolution,
            }
        if line not in edge["lines"]:
            edge["lines"].append(line)

    def edge_kind(self, ref_kind: str, target_kind: str) -> str | None:
        if ref_kind == "base":
            return "inherits" if target_kind == "class" else None
        if ref_kind == "decorator":
            return "decorated_by"
        if target_kind == "module":
            return None
        if ref_kind == "call":
            if target_kind == "class":
                return "instantiates"
            if target_kind in ("function", "method"):
                return "calls"
            return "references"
        return "references"

    def run(self) -> tuple[list[dict], list[dict], dict]:
        for f in self.modules.values():
            for ref in f.refs:
                status, target = self.resolve_ref(ref)
                if ref.kind == "call":
                    self.stats[status] += 1
                if status == "exact":
                    kind = self.edge_kind(ref.kind, self.nodes[target].kind)
                    if kind and not (target == ref.src and ref.kind != "call"):
                        self.add_edge(ref.src, target, kind, ref.line, "exact")
                elif status == "missing":
                    mid = f"missing:{target}"
                    self.missing.setdefault(
                        mid,
                        Node(
                            id=mid,
                            kind="missing",
                            name=target.rsplit(".", 1)[-1],
                            qualname=target,
                            file="",
                            module=target.rpartition(".")[0],
                            parent=None,
                            line=0,
                            end_line=0,
                        ).to_dict(),
                    )
                    kind = {"call": "calls", "base": "inherits", "decorator": "decorated_by"}.get(ref.kind, "references")
                    self.add_edge(ref.src, mid, kind, ref.line, "missing")
                elif status == "external" and ref.kind in ("call", "decorator", "base"):
                    ext = self.external.setdefault(ref.src, [])
                    if target not in ext and len(ext) < MAX_EXTERNAL:
                        ext.append(target)
                elif status in ("self_attr", "unknown") and ref.kind == "call":
                    self.unresolved[ref.src] += 1
            for imported in dict.fromkeys(f.module_imports):
                target = imported if imported in self.modules else imported.rpartition(".")[0]
                if target in self.modules and target != f.module:
                    self.add_edge(f.module, target, "imports", 0, "exact")

        nodes = []
        for f in self.modules.values():
            for n in f.nodes:
                d = n.to_dict()
                d["external"] = self.external.get(n.id, [])
                d["unresolved"] = self.unresolved.get(n.id, 0)
                nodes.append(d)
        nodes.extend(self.missing.values())
        return nodes, list(self.edges.values()), dict(self.stats)


class PythonAdapter:

    name = "python"
    extensions = {".py"}

    def extract(self, rel: str, text: str, cfg: Config) -> FileFacts:
        return _FileExtractor(rel, text, module_name(rel, cfg.source_roots), cfg).run()

    def resolve(self, facts: list[FileFacts]) -> tuple[list[dict], list[dict], dict]:
        return _Resolver(facts).run()
