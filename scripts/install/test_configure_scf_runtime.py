"""Regression tests for the shared 1..N-distro SCF runtime baseline."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("configure-scf-runtime.py")
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("configure_scf_runtime", SCRIPT)
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)
tomllib = runtime.tomllib


class SharedRuntimeTests(unittest.TestCase):
    def test_shared_agent_profile_is_selectable_without_changing_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            persona = shared / "profiles" / "dan"
            persona.mkdir(parents=True)
            (persona / "profile.toml").write_text(
                'name = "dan"\ninstructions_file = "developer_instructions.md"\n', encoding="utf-8")
            (persona / "developer_instructions.md").write_text(
                "You are Dan. Reply concisely.\n", encoding="utf-8")
            homes = [root / "distro1", root / "distro2"]
            with patch.object(runtime, "fetch_local_json", return_value=None):
                for home in homes:
                    runtime.configure(home, shared, "local-model", "local4321")
            canonical = shared / "config" / "profiles" / "dan.config.toml"
            profile = tomllib.loads(canonical.read_text(encoding="utf-8"))
            self.assertIn("You are Dan", profile["developer_instructions"])
            self.assertIn("SCF local-model tool discipline", profile["developer_instructions"])
            self.assertNotIn("model", profile)
            for home in homes:
                if os.name == "nt":
                    self.assertEqual((home / "dan.config.toml").read_text(encoding="utf-8"),
                                     canonical.read_text(encoding="utf-8"))
                else:
                    self.assertEqual((home / "dan.config.toml").resolve(), canonical.resolve())
                self.assertNotIn("You are Dan", tomllib.loads(
                    (home / "config.toml").read_text(encoding="utf-8"))["developer_instructions"])

    def test_agent_profile_rejects_instruction_path_escape(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            persona = root / "shared" / "profiles" / "dan"
            persona.mkdir(parents=True)
            (persona / "profile.toml").write_text(
                'name = "dan"\ninstructions_file = "../secret"\n', encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "invalid agent profile metadata"):
                runtime.register_agent_profiles(root / "home", root / "shared")

    def test_default_agent_refreshes_both_distros_without_changing_models(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            persona = shared / "profiles" / "dan"
            persona.mkdir(parents=True)
            (persona / "profile.toml").write_text(
                'name = "dan"\ninstructions_file = "developer_instructions.md"\n', encoding="utf-8")
            instructions_file = persona / "developer_instructions.md"
            instructions_file.write_text("You are Dan.\n", encoding="utf-8")
            homes = [root / "distro1", root / "distro2"]
            with patch.object(runtime, "fetch_local_json", return_value=None):
                for home in homes:
                    runtime.configure(home, shared, "local-model", "local4321")
            self.assertTrue(runtime.apply_default_agent(homes[0], shared, "dan", force=True))
            (shared / "config" / "default-agent-profile.json").write_text(
                '{"name":"dan"}\n', encoding="utf-8")
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(homes[1], shared)
            instructions_file.write_text("You are Dan. Revised persona.\n", encoding="utf-8")
            with patch.object(runtime, "fetch_local_json", return_value=None):
                for home in homes:
                    runtime.configure(home, shared)
            for home in homes:
                config_text = (home / "config.toml").read_text(encoding="utf-8")
                config = tomllib.loads(config_text)
                self.assertEqual(config["model"], "local-model")
                self.assertEqual(config["model_provider"], "local4321")
                self.assertIn("Revised persona", config["developer_instructions"])
                self.assertIn("# codex-scf-default-agent: dan", config_text)
                self.assertNotIn("profile =", config_text)
                self.assertNotIn("developer_instructions", tomllib.loads(
                    (home / "gpt.config.toml").read_text(encoding="utf-8")))

    def test_default_agent_preserves_unmarked_custom_instructions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            persona = shared / "profiles" / "dan"
            persona.mkdir(parents=True)
            (persona / "profile.toml").write_text(
                'name = "dan"\ninstructions_file = "developer_instructions.md"\n', encoding="utf-8")
            (persona / "developer_instructions.md").write_text("You are Dan.\n", encoding="utf-8")
            home = root / "home"
            home.mkdir()
            (home / "config.toml").write_text(
                'developer_instructions = "Custom persona"\n', encoding="utf-8")
            (shared / "config").mkdir()
            (shared / "config" / "default-agent-profile.json").write_text(
                '{"name":"dan"}\n', encoding="utf-8")
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(home, shared)
            self.assertEqual(tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
                             ["developer_instructions"], "Custom persona")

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
            self.assertEqual(cloud["model_providers"]["gpt_api"]["env_key"], "GPT_API_KEY")
            self.assertNotIn("gemini_api", cloud["model_providers"])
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

    def test_setup_does_not_rewrite_existing_shared_catalog_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            shared_config = shared / "config"
            shared_config.mkdir(parents=True)
            catalog = shared_config / "model_catalog.json"
            catalog.write_text(json.dumps({"models": [{"slug": "custom-model",
                                     "display_name": "keep this metadata"}]}), encoding="utf-8")
            before = catalog.read_bytes()
            home = root / "home"
            home.mkdir()
            home.joinpath("config.toml").write_text(
                'model_provider = "local4321"\n'
                f'model_catalog_json = {json.dumps(str(catalog))}\n', encoding="utf-8")
            responses = [
                {"data": [{"id": runtime.MODEL_SLUG}]},
                {"default_generation_settings": {"n_ctx": 36864}},
            ]
            with patch.object(runtime, "fetch_local_json", side_effect=responses):
                runtime.configure(home, shared)
            self.assertEqual(catalog.read_bytes(), before)
            configured = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(configured["model_catalog_json"], str(catalog))
            self.assertEqual(configured["model"], runtime.MODEL_SLUG)

    def test_setup_does_not_attach_shared_catalog_for_another_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            shared_config = shared / "config"
            shared_config.mkdir(parents=True)
            catalog = shared_config / "model_catalog.json"
            catalog.write_text(json.dumps({"models": [{"slug": "another-model"}]}), encoding="utf-8")
            before = catalog.read_bytes()
            home = root / "home"
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(home, shared, runtime.MODEL_SLUG, "local4321")
            configured = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            self.assertNotIn("model_catalog_json", configured)
            self.assertEqual(catalog.read_bytes(), before)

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
                self.assertEqual(set(config["model_providers"]), {"local4321"})
                gemini = tomllib.loads((home / "gemini.config.toml").read_text(encoding="utf-8"))
                self.assertEqual(gemini["model_providers"]["gemini_api"]["env_key"],
                                 "GEMINI_API_KEY")
                self.assertEqual(gemini["model_providers"]["gemini_api"]["wire_api"],
                                 "responses")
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
            self.assertIn("gpt_api", tomllib.loads((homes[0] / "gpt.config.toml").read_text())
                          ["model_providers"])
            self.assertFalse((shared / "config" / "model_catalog.json").exists())
            self.assertEqual(json.loads((shared / "config" / "local-model.json").read_text())
                             ["model"], "local-model")

    def test_ministral_seeds_reviewed_catalog_for_both_distros(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            homes = [root / "distro1", root / "distro2"]
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(homes[0], shared, runtime.MODEL_SLUG, "local4321")
                catalog_path = shared / "config" / "model_catalog.json"
                first = catalog_path.read_bytes()
                runtime.configure(homes[1], shared)
            self.assertEqual(catalog_path.read_bytes(), first)
            catalog = json.loads(first)
            expected_prompt = (SCRIPT.parent / "assets" /
                               "ministral-3-8b-reasoning-base-instructions.md").read_text(
                                   encoding="utf-8").strip()
            self.assertEqual(catalog["models"][0]["base_instructions"], expected_prompt)
            for home in homes:
                config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
                self.assertEqual(config["model_catalog_json"], str(catalog_path))
                self.assertEqual(config["model"], runtime.MODEL_SLUG)

    def test_legacy_cloud_tables_move_to_profile_and_custom_endpoint_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            home = root / "home"
            home.mkdir()
            defaults = runtime.PROVIDER_DEFAULTS["gemini_api"]
            legacy = '[model_providers.gemini_api]\n' + ''.join(
                f'{key} = {json.dumps(value)}\n' for key, value in defaults.items())
            (home / "config.toml").write_text(legacy, encoding="utf-8")
            with patch.object(runtime, "fetch_local_json", return_value=None):
                runtime.configure(home, shared)
            base = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            self.assertNotIn("gemini_api", base["model_providers"])
            profile = tomllib.loads((home / "gemini.config.toml").read_text(encoding="utf-8"))
            self.assertEqual(profile["model_providers"]["gemini_api"], defaults)
            custom = legacy.replace("gemini-gateway.example.invalid", "private-gateway.example.test")
            (home / "config.toml").write_text(custom, encoding="utf-8")
            with patch.object(runtime, "fetch_local_json", return_value=None):
                with self.assertRaisesRegex(SystemExit, "custom gemini_api settings differ"):
                    runtime.configure(home, shared)
            self.assertEqual((home / "config.toml").read_text(encoding="utf-8"), custom)


if __name__ == "__main__":
    unittest.main()
