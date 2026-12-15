"""只用临时合成数据与合成 JDBC 连接，不连数据库；连 NAS 隔离库的往返回归已于 2026-12-15 退役。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts/database/migrate.py"


class MigrationLauncherTest(unittest.TestCase):
    def test_launcher_exists(self):
        self.assertTrue(LAUNCHER.is_file())

    def test_rejects_private_config_permissions_without_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "migration.json"
            path.write_text('{"secret":"SYNTHETIC_PASSWORD_MUST_NOT_ESCAPE"}')
            path.chmod(0o644)
            result = subprocess.run(["python3", str(LAUNCHER), "--config", str(path)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("SYNTHETIC_PASSWORD", result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["reason"], "PRIVATE_FILE_PERMISSION")

    def test_synthetic_java_contract(self):
        spec = importlib.util.spec_from_file_location("database_migration_launcher", LAUNCHER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        try:
            cp, java, javac = module.build_runtime()
        except module.Rejected as error:
            if str(error) in {"JAVA21_UNAVAILABLE", "JAVA21_REQUIRED", "PINNED_DEPENDENCY_UNAVAILABLE"}:
                self.skipTest(str(error))
            raise
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run([str(javac), "--release", "21", "-cp", cp, "-d", temp,
                                     str(ROOT / "tests/database/MigrationContractTest.java")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(java), "-cp", temp + os.pathsep + cp, "MigrationContractTest"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            first = json.loads(result.stdout)
            self.assertEqual(first["failures"], 0)
            self.assertGreaterEqual(first["tests"], 30)
            result = subprocess.run([str(java), "-cp", temp + os.pathsep + cp, "MigrationContractTest"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(first["canonical_probe"], json.loads(result.stdout)["canonical_probe"])
