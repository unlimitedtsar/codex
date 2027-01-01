"""Safety and idempotence tests for the shared SCF model catalog helper."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import os
import stat
import tempfile
import unittest


SCRIPT = pathlib.Path(__file__).with_name("scf_model_catalog.py")
SPEC = importlib.util.spec_from_file_location("scf_model_catalog", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
catalog_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalog_tool)


class CatalogTests(unittest.TestCase):
    def test_repo_assets_seed_a_usable_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = pathlib.Path(temporary) / "shared" / "config" / "model_catalog.json"
            target.parent.parent.mkdir()
            self.assertTrue(catalog_tool.seed_if_missing(target, catalog_tool.MODEL_SLUG))
            entry = json.loads(target.read_text(encoding="utf-8"))["models"][0]
            self.assertEqual(entry["slug"], catalog_tool.MODEL_SLUG)
            self.assertTrue(entry["base_instructions"])
            self.assertEqual(entry["experimental_supported_tools"], [])

    def assets(self, root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
        template = root / "template.json"
        template.write_text(json.dumps({"models": [{
            "slug": catalog_tool.MODEL_SLUG,
            "description": "reviewed nonsecret template",
            "context_window": 32768,
            "max_context_window": 32768,
            "auto_compact_token_limit": 27525,
        }]}), encoding="utf-8")
        prompt = root / "base.md"
        prompt.write_text("Reviewed base prompt.\n", encoding="utf-8")
        return template, prompt

    def test_seed_only_matching_model_and_preserves_existing_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            template, prompt = self.assets(root)
            target = root / "shared" / "config" / "model_catalog.json"
            target.parent.parent.mkdir()
            self.assertFalse(catalog_tool.seed_if_missing(
                target, "another-local-model", template_path=template, prompt_path=prompt))
            self.assertFalse(target.exists())
            self.assertTrue(catalog_tool.seed_if_missing(
                target, catalog_tool.MODEL_SLUG, 36864,
                template_path=template, prompt_path=prompt))
            entry = json.loads(target.read_text(encoding="utf-8"))["models"][0]
            self.assertEqual(entry["base_instructions"], "Reviewed base prompt.")
            self.assertEqual(entry["context_window"], 36864)
            self.assertEqual(entry["max_context_window"], 36864)
            self.assertEqual(entry["auto_compact_token_limit"], 36864 * 84 // 100)
            original = target.read_bytes()
            prompt.write_text("A different prompt.\n", encoding="utf-8")
            self.assertFalse(catalog_tool.seed_if_missing(
                target, catalog_tool.MODEL_SLUG, template_path=template, prompt_path=prompt))
            self.assertEqual(target.read_bytes(), original)

    def test_seed_does_not_copy_an_existing_distro_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            template, prompt = self.assets(root)
            distro = root / "distro-catalog.json"
            distro.write_text('{"models":[{"slug":"local","description":"private value"}]}', encoding="utf-8")
            target = root / "shared" / "config" / "model_catalog.json"
            target.parent.parent.mkdir()
            self.assertTrue(catalog_tool.seed_if_missing(
                target, catalog_tool.MODEL_SLUG, template_path=template, prompt_path=prompt))
            self.assertNotIn("private value", target.read_text(encoding="utf-8"))
            self.assertIn("private value", distro.read_text(encoding="utf-8"))

    def test_sync_updates_only_base_and_backs_up_prior_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            template, prompt = self.assets(root)
            target = root / "shared" / "config" / "model_catalog.json"
            target.parent.mkdir(parents=True)
            original = {"custom_top": {"preserve": True}, "models": [
                {"slug": "another-model", "base_instructions": "other prompt", "custom": 7},
                {"slug": catalog_tool.MODEL_SLUG, "base_instructions": "old prompt", "custom": "keep"},
            ]}
            target.write_text(json.dumps(original), encoding="utf-8")
            if os.name != "nt":
                target.chmod(0o600)
            self.assertTrue(catalog_tool.sync_base(target, template_path=template, prompt_path=prompt))
            updated = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(updated["custom_top"], original["custom_top"])
            self.assertEqual(updated["models"][0], original["models"][0])
            self.assertEqual(updated["models"][1]["custom"], "keep")
            self.assertEqual(updated["models"][1]["base_instructions"], "Reviewed base prompt.")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            backups = list(target.parent.glob("model_catalog.json.codex-scf.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), original)
            self.assertFalse(catalog_tool.sync_base(target, template_path=template, prompt_path=prompt))
            self.assertEqual(len(list(target.parent.glob("*.bak"))), 1)

    def test_sync_rejects_missing_or_ambiguous_model_without_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            template, prompt = self.assets(root)
            target = root / "shared" / "config" / "model_catalog.json"
            target.parent.mkdir(parents=True)
            for entries in ([{"slug": "other"}],
                            [{"slug": catalog_tool.MODEL_SLUG}, {"slug": catalog_tool.MODEL_SLUG}]):
                target.write_text(json.dumps({"models": entries}), encoding="utf-8")
                original = target.read_bytes()
                with self.assertRaises(ValueError):
                    catalog_tool.sync_base(target, template_path=template, prompt_path=prompt)
                self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(target.parent.glob("*.bak")), [])

    def test_refuses_symlinked_catalog_and_config_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            template, prompt = self.assets(root)
            target = root / "shared" / "config" / "model_catalog.json"
            target.parent.mkdir(parents=True)
            other = root / "other.json"
            other.write_text("{}", encoding="utf-8")
            try:
                target.symlink_to(other)
            except OSError:
                self.skipTest("symlink creation unavailable")
            with self.assertRaises(ValueError):
                catalog_tool.seed_if_missing(target, template_path=template, prompt_path=prompt)
            with self.assertRaises(ValueError):
                catalog_tool.sync_base(target, template_path=template, prompt_path=prompt)
            target.unlink()
            target.parent.rmdir()
            target.parent.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                catalog_tool.seed_if_missing(target, template_path=template, prompt_path=prompt)


if __name__ == "__main__":
    unittest.main()
