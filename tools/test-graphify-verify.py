"""Regression fixtures for Graphify verification, without invoking Graphify."""

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "opencode/.config/opencode/scripts/graphify-verify.py"
)
SPEC = importlib.util.spec_from_file_location("graphify_verify", SCRIPT)
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)


def node(nid, source, kind="code", label=None, line=1):
    return {
        "id": nid,
        "label": label or nid,
        "file_type": kind,
        "source_file": source,
        "source_location": f"L{line}",
        "_origin": "ast",
    }


def edge(src, dst, relation, source, line=1):
    return {
        "source": src,
        "target": dst,
        "relation": relation,
        "source_file": source,
        "source_location": f"L{line}",
        "_origin": "ast",
        "confidence": "EXTRACTED",
    }


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "graphify-out").mkdir()
        (self.root / "main.py").write_text("def main():\n    return 1\n")
        self.graph = {"nodes": [node("main", "main.py")], "edges": [], "hyperedges": []}
        self.manifest = {"main.py": {"ast_hash": "fixture"}}

    def add_file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.manifest[name] = {"ast_hash": "fixture"}

    def result(self):
        (self.root / "graphify-out/graph.json").write_text(json.dumps(self.graph))
        (self.root / "graphify-out/manifest.json").write_text(json.dumps(self.manifest))
        return verifier.verify(self.root)

    def assert_blocked(self):
        result = self.result()
        self.assertEqual(result["status"], "BLOCKED", result)
        return result

    def dependency(self):
        self.add_file("package.json", '{"devDependencies": {"eslint": "10.13.0"}}\n')
        self.graph["nodes"] += [
            node("package", "package.json"),
            node("entry", "package.json", label="eslint@10.13.0"),
            node("ref_eslint", "package.json", "concept", "eslint"),
        ]
        self.graph["edges"] += [
            edge("package", "ref_eslint", "imports", "package.json"),
            edge("entry", "ref_eslint", "declares", "package.json"),
        ]

    def rationale(self):
        text = "A source docstring that explains why the code exists."
        self.add_file("why.py", f'"""{text}"""\nx = 1\n')
        self.graph["nodes"] += [
            node("why", "why.py"),
            node("why_rationale", "why.py", "rationale", text),
        ]
        self.graph["edges"].append(
            edge("why_rationale", "why", "rationale_for", "why.py")
        )

    def rescued_import(self, label="node:fs", raw="node:fs/promises", source=None):
        self.add_file("test.js", f'const m = await import("{raw}");\n')
        self.graph["nodes"].append(node("test", "test.js"))
        stub = {
            "id": "module",
            "label": label,
            "file_type": "code",
            "source_file": source or label,
            "_origin": "ast",
            "confidence": "EXTRACTED",
        }
        if not label.startswith("."):
            stub["type"] = "module"
        self.graph["nodes"].append(stub)
        self.graph["edges"].append(edge("test", "module", "dynamic_import", "test.js"))

    def test_plain_code_and_node_link_format(self):
        self.assertEqual(self.result()["status"], "PASS")
        self.graph["links"] = self.graph.pop("edges")
        self.assertEqual(self.result()["status"], "PASS")

    def test_sourced_dependency_concept_is_not_semantic_pollution(self):
        self.dependency()
        result = self.result()
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["counts"]["manifest_reference_nodes"], 1)

    def test_fake_ast_dependency_rejected(self):
        self.dependency()
        self.graph["nodes"][-1]["label"] = "not-declared"
        self.assert_blocked()

    def test_dependency_requires_declares_edge_and_current_declaration(self):
        self.dependency()
        original = copy.deepcopy(self.graph)
        self.graph["edges"].pop()
        self.assert_blocked()
        self.graph = original
        (self.root / "package.json").write_text('{"devDependencies": {}}')
        self.assert_blocked()

    def test_docstring_rationale_is_structural_source_annotation(self):
        self.rationale()
        result = self.result()
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["counts"]["rationale_nodes"], 1)

    def test_forged_rationale_and_non_docstring_literal_rejected(self):
        self.rationale()
        (self.root / "why.py").write_text(
            'x = "A source docstring that explains why the code exists."\n'
        )
        self.assert_blocked()

    def test_python_comment_and_js_comment(self):
        for name, text, label in (
            (
                "note.py",
                "# WHY: Keep a deterministic source check.\n",
                "# WHY: Keep a deterministic source check.",
            ),
            (
                "note.js",
                "// WHY: Keep a deterministic source check.\n",
                "WHY: Keep a deterministic source check.",
            ),
        ):
            with self.subTest(name=name):
                self.add_file(name, text)
                self.graph["nodes"] += [
                    node(name, name),
                    node(name + "_why", name, "rationale", label),
                ]
                self.graph["edges"].append(
                    edge(name + "_why", name, "rationale_for", name)
                )
                self.assertEqual(self.result()["status"], "PASS")

    def test_media_inventory_is_never_read_or_indexed(self):
        (self.root / "voice.wav").write_bytes(b"\xff\xfe\x00")
        self.manifest["voice.wav"] = {"ast_hash": "inventory"}
        original = verifier.bounded_read

        def no_media(path, limit):
            self.assertNotEqual(path.suffix, ".wav")
            return original(path, limit)

        with patch.object(verifier, "bounded_read", side_effect=no_media):
            result = self.result()
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["counts"]["inventory_only_entries"], 1)
        self.graph["nodes"].append(node("audio", "voice.wav"))
        self.assert_blocked()

    def test_empty_ast_code_and_fake_media_empty(self):
        self.add_file("data.json", "[]")
        self.manifest["data.json"]["ast_empty"] = True
        self.assertEqual(self.result()["counts"]["empty_ast_entries"], 1)
        self.add_file("paper.md", "# Not source code")
        self.manifest["paper.md"]["ast_empty"] = True
        self.assert_blocked()

    def test_bare_and_scoped_rescued_imports_are_hints(self):
        for label, raw in (
            ("node:fs", "node:fs/promises"),
            ("playwright", "playwright"),
            ("@scope/pkg", "@scope/pkg/feature"),
        ):
            with self.subTest(label=label):
                self.graph["nodes"] = self.graph["nodes"][:1]
                self.graph["edges"] = []
                self.rescued_import(label, raw)
                result = self.result()
                self.assertEqual(result["status"], "PASS", result)
                self.assertIn("module", result["unverified_hint_ids"])

    def test_rescued_relative_target_is_not_opened(self):
        self.rescued_import("./missing.js", "./missing.js", "missing.js")
        self.assertFalse((self.root / "missing.js").exists())
        self.assertEqual(self.result()["status"], "PASS")

    def test_fake_import_and_escaping_target_rejected(self):
        self.rescued_import("./missing.js", "./other.js", "missing.js")
        self.assert_blocked()
        self.graph["nodes"][-1]["label"] = "../../secret.js"
        self.graph["nodes"][-1]["source_file"] = "../../secret.js"
        self.assert_blocked()

    def test_external_stub_and_legacy_hint(self):
        self.graph["nodes"] += [
            {
                "id": "os",
                "label": "os",
                "file_type": "concept",
                "type": "external",
                "external": True,
                "source_file": "",
            },
            {
                "id": "symbol",
                "label": "symbol",
                "file_type": "code",
                "source_file": "",
                "source_location": "",
                "_origin": "ast",
            },
        ]
        self.graph["edges"] += [
            edge("main", "os", "imports", "main.py"),
            edge("main", "symbol", "references", "main.py"),
        ]
        result = self.result()
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(set(result["unverified_hint_ids"]), {"os", "symbol"})

    def test_unknown_sources_and_semantic_origins_rejected(self):
        for kind in ("concept", "document", "image", "rationale"):
            with self.subTest(kind=kind):
                self.graph["nodes"] = [
                    node("main", "main.py"),
                    node("bad", "main.py", kind),
                ]
                self.assert_blocked()
        self.graph["nodes"] = [node("main", "main.py")]
        self.graph["nodes"][0]["_origin"] = "semantic"
        self.assert_blocked()

    def test_path_traversal_and_symlink_sources(self):
        self.manifest["../outside.py"] = {}
        self.assert_blocked()
        del self.manifest["../outside.py"]
        (self.root / "alias.py").symlink_to(self.root / "main.py")
        self.manifest["alias.py"] = {}
        self.assert_blocked()

    def test_symlink_graph_is_rejected(self):
        self.result()
        path = self.root / "graphify-out/graph.json"
        path.rename(self.root / "saved.json")
        path.symlink_to(self.root / "saved.json")
        with self.assertRaisesRegex(ValueError, "symlink"):
            verifier.verify(self.root)

    def test_duplicate_ids_dangling_endpoints_and_conflicting_arrays(self):
        self.graph["nodes"].append(node("main", "main.py"))
        self.assert_blocked()
        self.graph["nodes"].pop()
        self.graph["edges"] = [edge("main", "unknown", "calls", "main.py")]
        self.assert_blocked()
        self.graph["links"] = []
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.result()

    def test_duplicate_json_keys_and_hyperedges_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            json.loads(
                '{"nodes": [], "nodes": []}', object_pairs_hook=verifier.unique_object
            )
        self.graph["hyperedges"] = [{"nodes": ["main"]}]
        with self.assertRaisesRegex(ValueError, "hyperedges"):
            self.result()


if __name__ == "__main__":
    unittest.main()
