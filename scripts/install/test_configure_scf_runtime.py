"""Regression tests for the shared 1..N-distro SCF runtime baseline."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("configure-scf-runtime.py")
SPEC = importlib.util.spec_from_file_location("configure_scf_runtime", SCRIPT)
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)
tomllib = runtime.tomllib


class SharedRuntimeTests(unittest.TestCase):
    def test_corrupt_multiline_instructions_repair_uses_final_delimiter(self):
        broken = ('model = "local"\n'
                  'developer_instructions = """\n'
                  'Old text with an embedded source diff:\n'
                  '+"""source docstring"""\n'
                  'More old text\n'
                  '"""\n'
                  '[features]\ndaemon_updates = true\n')
        fixed = runtime.set_developer_instructions(broken, "SCF policy")
        parsed = tomllib.loads(fixed)
        self.assertEqual(parsed["developer_instructions"], "SCF policy")
        self.assertTrue(parsed["features"]["daemon_updates"])
        self.assertNotIn("More old text", fixed)

    def test_existing_multiline_instructions_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            original = ('model = "local"\nmodel_provider = "local4321"\n'
                        'developer_instructions = """\nKeep my custom coding persona.\n"""\n')
            (home / "config.toml").write_text(original)
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(home, root / "shared")
            result = (home / "config.toml").read_text()
            self.assertIn('Keep my custom coding persona.', result)
            self.assertEqual(tomllib.loads(result)["developer_instructions"].strip(),
                             "Keep my custom coding persona.")

    def test_fresh_local_and_cloud_distros_keep_distinct_models(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(root / "local", shared, "local-model", "local4321")
                runtime.configure(root / "cloud", shared, "cloud-model", "gpt_api")
                runtime.configure(root / "cloud", shared, "cloud-model", "gpt_api")
            local = tomllib.loads((root / "local" / "config.toml").read_text())
            cloud = tomllib.loads((root / "cloud" / "config.toml").read_text())
            self.assertEqual(local["model"], "local-model")
            self.assertEqual(local["model_provider"], "local4321")
            self.assertEqual(cloud["model"], "cloud-model")
            self.assertEqual(cloud["model_provider"], "gpt_api")
            self.assertEqual(json.loads((shared / "config" / "local-model.json").read_text())["model"],
                             "local-model")

    def test_existing_catalog_with_secret_value_stays_local(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            home.mkdir()
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps({"models": [{"slug": "local",
                              "display_name": "private-token-value"}]}))
            (home / "config.toml").write_text(
                'model = "local"\nmodel_provider = "local4321"\n'
                f'model_catalog_json = {json.dumps(str(catalog))}\n'
            )
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(home, root / "shared")
            self.assertFalse((root / "shared" / "config" / "model_catalog.json").exists())
            self.assertEqual(tomllib.loads((home / "config.toml").read_text())
                             ["model_catalog_json"], str(catalog))

    def test_two_distro_config_preserves_local_state_and_uses_shared_baseline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "codex-scf"
            homes = [root / "distro1", root / "distro2"]
            for home in homes:
                home.mkdir()
                (home / "requirements.toml").write_text(
                    '[security]\nallowed_domains = ["example.test"]\n\n[features]\n'
                    'daemon_updates = true\n', encoding="utf-8"
                )
            catalog = root / "original-catalog.json"
            catalog.write_text(json.dumps({"models": [{"slug": "local-model"}]}), encoding="utf-8")
            (homes[0] / "config.toml").write_text(
                'model = "local-model"\n'
                f'model_catalog_json = {json.dumps(str(catalog))}\n'
                '[projects."/project-one"]\ntrust_level = "trusted"\n', encoding="utf-8"
            )
            (homes[0] / "gpt.config.toml").write_text(
                'model_provider = "gpt_api"\nmodel = "user-chosen-model"\n', encoding="utf-8"
            )
            with patch.object(runtime, "fetch_local_json", return_value=None):
                for home in homes:
                    runtime.configure(home, shared)
                first = [(home / "config.toml").read_bytes() for home in homes]
                for home in homes:
                    runtime.configure(home, shared)
                self.assertEqual(first, [(home / "config.toml").read_bytes() for home in homes])
            for home in homes:
                config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
                requirements = tomllib.loads((home / "requirements.toml").read_text(encoding="utf-8"))
                if home == homes[0]:
                    self.assertEqual(config["model_catalog_json"], str(catalog))
                else:
                    self.assertNotIn("model_catalog_json", config)
                self.assertEqual(config["model"], "local-model")
                self.assertEqual(set(config["model_providers"]),
                                 {"local4321", "gpt_api", "gemini_api", "deepseek_api"})
                self.assertFalse(config["features"]["daemon_updates"])
                self.assertTrue(config["features"]["daemon_auto_start"])
                self.assertFalse(requirements["features"]["daemon_updates"])
                self.assertEqual(requirements["security"]["allowed_domains"], ["example.test"])
                self.assertTrue((home / "gemini.config.toml").is_file())
                if os.name != "nt":
                    self.assertEqual((home / "gemini.config.toml").resolve(),
                                     (shared / "config" / "profiles" / "gemini.config.toml").resolve())
            self.assertEqual(tomllib.loads((homes[0] / "config.toml").read_text())
                             ["projects"]["/project-one"]["trust_level"], "trusted")
            self.assertIn('model = "user-chosen-model"', (homes[0] / "gpt.config.toml").read_text())
            self.assertFalse((shared / "config" / "model_catalog.json").exists())
            self.assertEqual(json.loads((shared / "config" / "local-model.json").read_text())
                             ["model"], "local-model")


if __name__ == "__main__":
    unittest.main()
