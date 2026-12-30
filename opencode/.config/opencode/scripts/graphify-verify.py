"""Read-only checks for Graphify 0.9.95 raw graphs; never execute source code."""

import argparse
import ast
import io
import json
import posixpath
import re
import stat
import sys
import textwrap
import tokenize
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

MAX_JSON = 64 * 1024 * 1024
MAX_SOURCE = 4 * 1024 * 1024
SOURCE_KEYS = {"id", "label", "file_type", "source_file", "source_location", "_origin"}
IMPORTS = {"imports", "imports_from", "re_exports", "dynamic_import"}
CODE_SUFFIXES = {
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".rs",
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".cxx",
    ".hpp",
    ".cs",
    ".go",
    ".java",
    ".kt",
    ".kts",
    ".rb",
    ".php",
    ".swift",
    ".scala",
    ".sc",
    ".lua",
    ".r",
    ".R",
    ".jl",
    ".ex",
    ".exs",
    ".erl",
    ".hrl",
    ".clj",
    ".cljs",
    ".cljc",
    ".hs",
    ".ml",
    ".mli",
    ".sql",
    ".tf",
    ".tfvars",
    ".dart",
    ".vue",
    ".svelte",
    ".astro",
    ".html",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".json",
    ".jsonc",
    ".toml",
    ".yaml",
    ".yml",
    ".xml",
    ".lisp",
    ".cl",
    ".lsp",
}
MARKERS = ("NOTE:", "IMPORTANT:", "HACK:", "WHY:", "RATIONALE:", "TODO:", "FIXME:")
DEP_KEYS = {
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
    "bundleDependencies",
    "bundledDependencies",
}


def relative(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    parts = value.split("/")
    return not value.startswith("/") and all(p not in {"", ".", ".."} for p in parts)


def confined(root, name):
    if not relative(name):
        raise ValueError(f"not a normalized relative path: {name!r}")
    path = root
    for part in name.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlink in path: {name}")
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"not a regular file: {name}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"path escapes workspace: {name}")
    return path


def bounded_read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file exceeds {limit}-byte verification limit: {path.name}")
    return data.decode("utf-8")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def load_json(path):
    return json.loads(bounded_read(path, MAX_JSON), object_pairs_hook=unique_object)


def shorten(text):
    label = textwrap.shorten(text, width=80, placeholder="…")
    flat = " ".join(text.split())
    return (
        (flat if len(flat) <= 80 else flat[:79] + "…") if label in {"", "…"} else label
    )


def verify(workspace):
    root = Path(workspace).resolve(strict=True)
    graph_path = confined(root, "graphify-out/graph.json")
    manifest_path = confined(root, "graphify-out/manifest.json")
    graph, manifest = load_json(graph_path), load_json(manifest_path)
    if not isinstance(graph, dict) or not isinstance(manifest, dict):
        raise TypeError("graph and manifest must be JSON objects")
    nodes = graph.get("nodes")
    edges = graph.get("edges", graph.get("links"))
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise TypeError("expected nodes and edges/links arrays")
    if "edges" in graph and "links" in graph and graph["edges"] != graph["links"]:
        raise ValueError("conflicting edges and links arrays")
    if graph.get("hyperedges"):
        raise ValueError(
            "nonempty hyperedges are not part of the reviewed AST-only format"
        )
    errors, counts = [], Counter()
    paths, content, rationales = {}, {}, {}
    by_id, incoming, outgoing = {}, defaultdict(list), defaultdict(list)
    grounded, hints, indexed = set(), set(), set()

    def error(message):
        counts["error_count"] += 1
        if len(errors) < 100:
            errors.append(message)

    for name, row in manifest.items():
        try:
            if not isinstance(row, dict):
                raise TypeError(f"manifest row is not an object: {name}")
            paths[name] = confined(root, name)
        except (OSError, ValueError, TypeError) as exc:
            error(str(exc))

    def code(name):
        path = paths.get(name)
        if path is None:
            return False
        if path.suffix in CODE_SUFFIXES or path.name in {
            "Makefile",
            "Dockerfile",
            "go.mod",
        }:
            return True
        if not path.suffix:
            with path.open("rb") as stream:
                return bool(
                    re.match(
                        rb"#![^\n]*(?:python|bash|/sh|node|ruby|perl)\b",
                        stream.read(256),
                    )
                )
        return False

    def source(name):
        # Call only for already-confined, code-classified manifest keys.
        if name not in paths or not code(name):
            raise ValueError(f"not an indexed code source: {name}")
        if name not in content:
            content[name] = bounded_read(paths[name], MAX_SOURCE)
        return content[name]

    for node in nodes:
        if (
            not isinstance(node, dict)
            or not isinstance(node.get("id"), str)
            or not node["id"]
        ):
            error("node must have a nonempty string ID")
            continue
        nid = node["id"]
        if nid in by_id:
            error(f"duplicate node ID: {nid}")
        by_id[nid] = node
        sf = node.get("source_file")
        if node.get("file_type") == "code" and sf in paths:
            if node.get("_origin") != "ast" or not code(sf):
                error(f"code node lacks reviewed AST/code provenance: {nid}")
            else:
                grounded.add(nid)
                indexed.add(sf)

    for edge in edges:
        if not isinstance(edge, dict):
            error("edge is not an object")
            continue
        src, dst = edge.get("source"), edge.get("target")
        if (
            not isinstance(src, str)
            or not isinstance(dst, str)
            or src not in by_id
            or dst not in by_id
        ):
            error("edge has an undeclared or invalid endpoint")
            continue
        incoming[dst].append(edge)
        outgoing[src].append(edge)
        sf = edge.get("source_file", "")
        if sf:
            if sf not in paths or not code(sf):
                error(f"edge source is not confined code: {src} -> {dst}")
            else:
                indexed.add(sf)
        if edge.get("_origin") not in {None, "ast"}:
            error(f"non-AST edge: {src} -> {dst}")

    def linked_import(nid):
        return [
            e
            for e in incoming[nid]
            if e["source"] in grounded and e.get("relation") in IMPORTS
        ]

    def legacy_hint(node):
        return (
            set(node) == SOURCE_KEYS
            and node.get("_origin") == "ast"
            and node.get("file_type") == "code"
            and node.get("source_file") == ""
            and node.get("source_location") == ""
            and isinstance(node.get("label"), str)
            and bool(node["label"])
        )

    def rationale_matches(node):
        sf = node["source_file"]
        text = source(sf)
        if sf not in rationales:
            candidates = {}
            if paths[sf].suffix == ".py":
                tree = ast.parse(text)
                for owner in ast.walk(tree):
                    if isinstance(
                        owner,
                        (
                            ast.Module,
                            ast.ClassDef,
                            ast.FunctionDef,
                            ast.AsyncFunctionDef,
                        ),
                    ):
                        body = owner.body
                        if (
                            body
                            and isinstance(body[0], ast.Expr)
                            and isinstance(body[0].value, ast.Constant)
                            and isinstance(body[0].value.value, str)
                        ):
                            expr = body[0].value
                            raw = (
                                ast.get_source_segment(text, expr).strip("\"'").strip()
                            )
                            candidates[expr.lineno] = shorten(raw)
                for token in tokenize.generate_tokens(io.StringIO(text).readline):
                    if token.type == tokenize.COMMENT and token.string.startswith(
                        tuple("# " + p for p in MARKERS)
                    ):
                        candidates[token.start[0]] = shorten(token.string)
            elif paths[sf].suffix in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
                for line, value in enumerate(text.splitlines(), 1):
                    stripped = value.strip()
                    if stripped.startswith(
                        tuple(prefix + p for prefix in ("// ", "* ") for p in MARKERS)
                    ):
                        candidates[line] = shorten(stripped.lstrip("/* "))
            rationales[sf] = candidates
        match = re.fullmatch(r"L([1-9][0-9]*)", node.get("source_location", ""))
        return bool(match and rationales[sf].get(int(match[1])) == node.get("label"))

    for nid, node in by_id.items():
        if nid in grounded:
            counts["code_nodes"] += 1
            continue
        sf, kind = node.get("source_file"), node.get("file_type")
        try:
            if (
                kind == "concept"
                and set(node) == SOURCE_KEYS
                and node.get("_origin") == "ast"
                and sf in paths
                and PurePosixPath(sf).name == "package.json"
            ):
                data = json.loads(source(sf), object_pairs_hook=unique_object)
                label = node.get("label")
                if not isinstance(label, str) or nid != "ref_" + re.sub(
                    r"[^\w]+", "_", label.lower()
                ).strip("_"):
                    raise ValueError("dependency reference has an invalid ID/label")
                declared = any(
                    isinstance(data.get(key), dict)
                    and isinstance(data[key].get(label), str)
                    and data[key][label].strip()
                    for key in DEP_KEYS
                )
                declarations = [
                    e
                    for e in incoming[nid]
                    if e.get("relation") == "declares"
                    and e["source"] in grounded
                    and e.get("source_file") == sf
                    and e.get("source_location") == node["source_location"]
                ]
                imports = [e for e in linked_import(nid) if e.get("source_file") == sf]
                location = re.fullmatch(r"L([1-9][0-9]*)", node["source_location"])
                lines = source(sf).splitlines()
                line = int(location[1]) if location else 0
                on_line = 0 < line <= len(lines) and re.search(
                    re.escape(json.dumps(label, ensure_ascii=False)) + r"\s*:",
                    lines[line - 1],
                )
                if not (declared and declarations and imports and on_line):
                    raise ValueError(
                        "dependency reference does not match its manifest declaration and edges"
                    )
                counts["manifest_reference_nodes"] += 1
                indexed.add(sf)
            elif (
                kind == "rationale"
                and set(node) == SOURCE_KEYS
                and node.get("_origin") == "ast"
                and sf in paths
                and code(sf)
            ):
                linked = any(
                    e.get("relation") == "rationale_for"
                    and e["target"] in grounded
                    and by_id[e["target"]]["source_file"] == sf
                    and e.get("source_file") == sf
                    and e.get("source_location") == node["source_location"]
                    for e in outgoing[nid]
                )
                if not linked or not rationale_matches(node):
                    raise ValueError(
                        "rationale does not match a current source annotation and rationale_for edge"
                    )
                counts["rationale_nodes"] += 1
                indexed.add(sf)
            elif (
                kind == "concept"
                and set(node)
                == {"id", "label", "file_type", "type", "external", "source_file"}
                and node.get("external") is True
                and node.get("type") == "external"
                and sf == ""
                and nid == node.get("label")
                and linked_import(nid)
            ):
                hints.add(nid)
                counts["external_import_hints"] += 1
            elif legacy_hint(node) and (
                any(e["source"] in grounded for e in incoming[nid])
                or any(e["target"] in grounded for e in outgoing[nid])
            ):
                hints.add(nid)
                counts["legacy_ast_hints"] += 1
            elif (
                kind == "code"
                and node.get("_origin") == "ast"
                and node.get("confidence") == "EXTRACTED"
                and sf not in manifest
            ):
                # Reviewed JS rescue format. Its source_file is a module token
                # or unresolved import target, NOT permission to read a file.
                keys = {
                    "id",
                    "label",
                    "file_type",
                    "source_file",
                    "confidence",
                    "_origin",
                }
                label = node.get("label")
                external = (
                    set(node) == keys | {"type"}
                    and node.get("type") == "module"
                    and sf == label
                    and isinstance(sf, str)
                    and not sf.startswith((".", "/"))
                    and ".." not in sf.split("/")
                )
                local = (
                    set(node) == keys
                    and isinstance(label, str)
                    and label.startswith(".")
                    and relative(sf)
                )
                evidence = False
                if isinstance(label, str) and (external or local):
                    pattern = re.compile(r"\bimport\s*\(\s*(['\"`])([^'\"`\n]+)\1\s*\)")
                    for edge in linked_import(nid):
                        origin = edge.get("source_file")
                        if origin not in paths or paths[origin].suffix not in {
                            ".js",
                            ".mjs",
                            ".cjs",
                            ".ts",
                            ".tsx",
                            ".jsx",
                            ".vue",
                            ".svelte",
                            ".astro",
                        }:
                            continue
                        if (
                            local
                            and posixpath.normpath(
                                posixpath.join(posixpath.dirname(origin), label)
                            )
                            != sf
                        ):
                            continue
                        for match in pattern.finditer(source(origin)):
                            raw = match[2]
                            parts = raw.split("/")
                            package = (
                                "/".join(parts[:2]) if raw.startswith("@") else parts[0]
                            )
                            if (local and raw == label) or (
                                external and package == label
                            ):
                                evidence = True
                                break
                        if evidence:
                            break
                if not evidence:
                    raise ValueError(
                        "unresolved import lacks a matching literal import in confined code"
                    )
                hints.add(nid)
                counts["rescued_import_hints"] += 1
            else:
                raise ValueError("unsupported node provenance, shape or source")
        except (
            OSError,
            ValueError,
            SyntaxError,
            tokenize.TokenError,
            KeyError,
            TypeError,
        ) as exc:
            error(f"{nid}: {exc}")

    for name, row in manifest.items():
        if name not in paths:
            continue
        if name in indexed:
            continue
        if row.get("ast_empty") is True:
            if (
                not code(name)
                or not isinstance(row.get("ast_hash"), str)
                or not row["ast_hash"]
            ):
                error(f"invalid intentionally empty AST entry: {name}")
            else:
                counts["empty_ast_entries"] += 1
        else:
            # An inventory row alone is neither AST evidence nor proof of a
            # semantic extraction. Do not read its content (e.g. a .wav file).
            counts["inventory_only_entries"] += 1
    counts["indexed_sources"] = len(indexed)
    if not grounded:
        error("graph has no grounded code nodes")
    return {
        "status": "BLOCKED" if errors else "PASS",
        "graph": str(graph_path),
        "source_root": str(root),
        "counts": dict(sorted(counts.items())),
        "unverified_hint_ids": sorted(hints),
        "errors": errors,
        "scope": "source/format checks, not source freshness or behavioral correctness",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace", required=True, help="explicit workspace whose graph is verified"
    )
    parser.add_argument(
        "--include-hints",
        action="store_true",
        help="include IDs that must be discarded from query evidence",
    )
    args = parser.parse_args()
    try:
        result = verify(args.workspace)
    except (OSError, ValueError, TypeError) as exc:
        result = {"status": "BLOCKED", "errors": [str(exc)]}
    if not args.include_hints and "unverified_hint_ids" in result:
        result["unverified_hint_count"] = len(result.pop("unverified_hint_ids"))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
