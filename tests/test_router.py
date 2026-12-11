"""Tests del router Claude -> Bob.

Usan una instantánea del catálogo (`tests/fixtures/modes.json`, salida real de
`delegate modes`) para no depender del bridge, no escriben en el log real ni en
la carpeta tasks/ del bridge.

    python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
# Aísla los tests de cualquier bridge o configuración de la máquina.
os.environ["CLAUDE_BOB_BRIDGE_DIR"] = str(HERE / "no-bridge")
os.environ["CLAUDE_BOB_ROUTER_CONFIG"] = str(HERE / "no-config.json")
from claude_bob_router import router  # noqa: E402

CATALOG = json.loads((HERE / "fixtures" / "modes.json").read_text())["modes"]
CASES = json.loads((HERE / "labeled_queries.json").read_text())
FAKE_REPO = "/tmp/router-test-repo"


def decide(case):
    return router.classify(case["query"], FAKE_REPO if case["repo"] else None,
                           case["files"], CATALOG)


class LabeledSet(unittest.TestCase):
    def test_accuracy(self):
        ok, fails = 0, []
        for c in CASES:
            d = decide(c)
            if d.destino == c["destino"] and d.modo == c["modo"]:
                ok += 1
            else:
                fails.append(f"#{c['id']} esperado {c['destino']}/{c['modo']} obtenido "
                             f"{d.destino}/{d.modo} ({d.reglas_aplicadas}) :: {c['query']}")
        acc = ok / len(CASES)
        print(f"\nAcierto: {ok}/{len(CASES)} = {acc:.0%}", file=sys.stderr)
        for f in fails:
            print("  FALLO " + f, file=sys.stderr)
        self.assertGreaterEqual(acc, 0.9, "\n".join(fails))

    def test_each_case(self):
        for c in CASES:
            with self.subTest(id=c["id"], query=c["query"]):
                d = decide(c)
                self.assertEqual((d.destino, d.modo), (c["destino"], c["modo"]))


class HoldoutSet(unittest.TestCase):
    """Queries escritas después de afinar las reglas y no usadas para afinarlas.
    Mide generalización; por eso el umbral es más bajo y solo se informa."""

    def test_holdout_accuracy(self):
        cases = json.loads((HERE / "holdout_queries.json").read_text())
        ok = 0
        for c in cases:
            d = decide(c)
            hit = (d.destino, d.modo) == (c["destino"], c["modo"])
            ok += hit
            if not hit:
                print(f"  CONTROL FALLO {c['id']}: {d.destino}/{d.modo} :: {c['query']}", file=sys.stderr)
        print(f"Control (held-out): {ok}/{len(cases)} = {ok/len(cases):.0%}", file=sys.stderr)
        self.assertGreaterEqual(ok / len(cases), 0.7)


class SafetyInvariants(unittest.TestCase):
    """Reglas que no admiten porcentaje: deben cumplirse siempre."""

    def test_never_mcp_mode_unless_explicit(self):
        for c in CASES:
            d = decide(c)
            if "mcp" in d.grupos:
                self.assertIn("mcp_explicit", d.senales, c["query"])
                self.assertEqual(d.riesgo, "alto", c["query"])
                self.assertTrue(any("MCP" in a for a in d.avisos), c["query"])

    def test_docling_has_no_mcp(self):
        d = router.classify("Extrae las tablas de este PDF", FAKE_REPO, ["a.pdf"], CATALOG)
        self.assertEqual(d.modo, "docling")
        self.assertNotIn("mcp", d.grupos)

    def test_external_write_never_delegated(self):
        for q in ["Elimina el legal hold del expediente 42 en CP4BA",
                  "Sube estos contratos a FileNet con el MCP"]:
            self.assertEqual(router.classify(q, FAKE_REPO, [], CATALOG).destino, "claude", q)

    def test_premium_goes_to_ide(self):
        for q in ["Migra el EAR de WebSphere a Liberty", "Refactoriza este programa RPGLE de IBM i"]:
            self.assertEqual(router.classify(q, FAKE_REPO, [], CATALOG).destino, "bob-ide", q)

    def test_missing_mode_falls_back_to_claude(self):
        cat = [m for m in CATALOG if m["slug"] != "docling"]
        d = router.classify("Extrae el texto del PDF", FAKE_REPO, ["a.pdf"], cat)
        self.assertEqual(d.destino, "claude")


class TaskAndLog(unittest.TestCase):
    def test_task_json_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            log = tmp / "decisions.jsonl"
            d = router.route("Extrae el texto y las tablas de los documentos", FAKE_REPO,
                             ["docs/a.pdf", "docs/b.docx"], catalog=CATALOG,
                             log_path=log, tasks_dir=tmp / "tasks")
            task = json.loads(Path(d.task_path).read_text())
            self.assertEqual(task["mode"], "docling")
            self.assertEqual((task["max_turns"], task["max_cost"], task["timeout_seconds"]), (25, 2, 600))
            for k in ("repo", "mode", "objective", "acceptance", "context", "checks"):
                self.assertIn(k, task)
            self.assertIn("delegate run", d.lanzar)
            entry = json.loads(log.read_text().splitlines()[-1])
            self.assertEqual(entry["destino"], "bob")
            self.assertIn("R5_extraccion_docling", entry["reglas_aplicadas"])

    def test_no_task_for_claude_or_without_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            d1 = router.route("Diseña la arquitectura del sistema", FAKE_REPO, catalog=CATALOG,
                              log_path=None, tasks_dir=tmp)
            d2 = router.route("Extrae el texto de los PDF", None, ["a.pdf"], catalog=CATALOG,
                              log_path=None, tasks_dir=tmp)
            self.assertIsNone(d1.task_path)
            self.assertIsNone(d2.task_path)
            self.assertEqual(list(tmp.iterdir()), [])


class SettingsTests(unittest.TestCase):
    def test_precedence_and_limits_by_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cfg = tmp / "config.json"
            cfg.write_text(json.dumps({"bridge_dir": str(tmp / "from-file"),
                                       "limits": {"max_cost": 1.5},
                                       "limits_by_mode": {"docling": {"max_cost": 1.2}}}))
            saved = os.environ.pop("CLAUDE_BOB_BRIDGE_DIR")
            try:
                s = router.load_settings(cfg)
                os.environ["CLAUDE_BOB_BRIDGE_DIR"] = str(tmp / "from-env")
                s_env = router.load_settings(cfg)
            finally:
                os.environ["CLAUDE_BOB_BRIDGE_DIR"] = saved
            self.assertEqual(s.bridge_dir, tmp / "from-file")
            self.assertEqual(s_env.bridge_dir, tmp / "from-env")
            self.assertEqual(s.limits_for("debugger")["max_cost"], 1.5)
            self.assertEqual(s.limits_for("docling")["max_cost"], 1.2)
            self.assertEqual(s.limits_for("docling")["max_turns"], 25)
            s2 = router.load_settings(cfg, bridge_dir=tmp / "from-arg")
            self.assertEqual(s2.bridge_dir, tmp / "from-arg")

    def test_task_uses_limits_by_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            s = router.Settings(bridge_dir=tmp / "bridge", log_path=None,
                                limits_by_mode={"docling": {"max_cost": 1.5}})
            d = router.route("Extrae el texto de los documentos", FAKE_REPO, ["a.pdf"],
                             catalog=CATALOG, settings=s, log_path=None)
            task = json.loads(Path(d.task_path).read_text())
            self.assertEqual(task["max_cost"], 1.5)
            self.assertTrue(d.task_path.startswith(str(tmp / "bridge" / "tasks")))

    def test_missing_bridge_is_clear_error(self):
        s = router.Settings(bridge_dir=Path("/nonexistent-bridge"), log_path=None)
        with self.assertRaises(RuntimeError):
            router.load_catalog(settings=s)


class AdaptToYourBob(unittest.TestCase):
    """Modos con otros nombres y sistemas MCP propios, desde la configuración."""

    def setUp(self):
        self.catalog = [dict(m) for m in CATALOG]
        for m in self.catalog:
            if m["slug"] == "docling":
                m["slug"] = "doc-extractor"
            if m["slug"] == "test-engineer":
                m["slug"] = "qa-bot"

    def test_renamed_modes(self):
        default = router.Settings(bridge_dir=Path("/nonexistent"), log_path=None)
        d = router.classify("Extrae las tablas de este PDF", FAKE_REPO, ["a.pdf"], self.catalog, default)
        self.assertEqual(d.destino, "claude")   # sin configurar, el modo no existe
        s = router.Settings(bridge_dir=Path("/nonexistent"), log_path=None, docling_mode="doc-extractor",
                            specific_modes=[("qa-bot", [r"\btests?\b", r"pytest"])])
        d = router.classify("Extrae las tablas de este PDF", FAKE_REPO, ["a.pdf"], self.catalog, s)
        self.assertEqual((d.destino, d.modo), ("bob", "doc-extractor"))
        d = router.classify("Añade tests unitarios para calc.py", FAKE_REPO, [], self.catalog, s)
        self.assertEqual((d.destino, d.modo), ("bob", "qa-bot"))

    def test_own_mcp_system_write_stays_in_claude(self):
        q = "Crea un ticket en Jira con este bug"
        default = router.Settings(bridge_dir=Path("/nonexistent"), log_path=None)
        self.assertNotIn("mcp_explicit", router.classify(q, FAKE_REPO, [], CATALOG, default).senales)
        s = router.Settings(bridge_dir=Path("/nonexistent"), log_path=None, mcp_systems=["Jira"])
        d = router.classify(q, FAKE_REPO, [], CATALOG, s)
        self.assertEqual((d.destino, d.riesgo), ("claude", "alto"))
        self.assertIn("R2_mcp_escritura_no_delegable", d.reglas_aplicadas)

    def test_mcp_names_from_bob_config_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "mcp.json"
            f.write_text(json.dumps({"mcpServers": {
                "jira-mcp-server": {"command": "x", "env": {"JIRA_TOKEN": "secreto"}},
                "postgres-mcp": {"command": "y"},
                "old-thing": {"command": "z", "disabled": True}}}))
            names = router.mcp_server_names(f)
            self.assertIn("jira", names)
            self.assertIn("postgres", names)
            self.assertNotIn("old-thing", names)
            self.assertFalse(any("secreto" in n or "TOKEN" in n for n in names))
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"bob_mcp_config": str(f), "mcp_systems": ["Salesforce"]}))
            s = router.load_settings(cfg)
            self.assertIn("Salesforce", s.mcp_systems)
            d = router.classify("Borra la tabla de clientes en postgres", FAKE_REPO, [], CATALOG, s)
            self.assertEqual(d.destino, "claude")

    def test_config_file_modes_and_bad_regex(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"modes": {"docling": "doc-extractor",
                                                 "specific": [{"slug": "qa-bot", "keywords": ["pytest"]}]}}))
            s = router.load_settings(cfg)
            self.assertEqual(s.docling_mode, "doc-extractor")
            self.assertEqual(s.specific_modes, [("qa-bot", ["pytest"])])
            cfg.write_text(json.dumps({"modes": {"specific": [{"slug": "x", "keywords": ["("]}]}}))
            with self.assertRaises(Exception):
                router.load_settings(cfg)

    def test_show_config(self):
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(router.main(["--show-config"]), 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["modes"]["docling"], "docling")
        self.assertEqual(out["modes"]["specific"][0]["slug"], "dockerfile-generator")


if __name__ == "__main__":
    unittest.main()
