"""Focused safety tests for the opt-in SCF rolling-summary config helper."""

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


SCRIPT = Path(__file__).with_name("enable-scf-rolling-summary.py")
SPEC = importlib.util.spec_from_file_location("enable_scf_rolling_summary", SCRIPT)
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)


class ActivationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.base = root / "config.toml"
        self.cloud = root / "profiles"
        self.cloud.mkdir()
        self.base.write_text('model_provider = "local4321"\nmodel = "custom-model"\n\n'
                             '[model_providers.local4321]\n'
                             'base_url = "http://127.0.0.1:4321/v1"\n', encoding="utf-8")
        for name, provider in HELPER.CLOUD_PROFILES.items():
            (self.cloud / name).write_text(
                f'model_provider = "{provider}"\nmodel = "custom-{provider}"\n'
                f'[model_providers.{provider}]\nbase_url = "https://example.invalid/v1"\n',
                encoding="utf-8")

    def parsed(self, path):
        return tomllib.loads(path.read_text(encoding="utf-8"))

    def test_all_profiles_updated_cloud_first_and_customization_preserved(self):
        changed = HELPER.activate(self.base, self.cloud)
        self.assertEqual([path for path, _ in changed],
                         [self.cloud / name for name in HELPER.CLOUD_PROFILES] + [self.base])
        self.assertEqual(len(changed), 4)
        for path, backup in changed:
            self.assertTrue(backup.is_file())
            self.assertNotIn("scf_rolling_summary", backup.read_text(encoding="utf-8"))
        base = self.parsed(self.base)
        self.assertEqual(base["model"], "custom-model")
        self.assertEqual(base["scf_rolling_summary"], {"enabled": True, **HELPER.DEFAULTS})
        for name, provider in HELPER.CLOUD_PROFILES.items():
            cloud = self.parsed(self.cloud / name)
            self.assertEqual(cloud["model"], f"custom-{provider}")
            self.assertEqual(cloud["scf_rolling_summary"]["enabled"], False)

    def test_idempotent_and_preserves_local_numeric_tuning(self):
        self.base.write_text(self.base.read_text(encoding="utf-8") +
                             '\n[scf_rolling_summary]\n'
                             'enabled = false\ntrigger_delta_tokens = 4096\n', encoding="utf-8")
        HELPER.activate(self.base, self.cloud)
        self.assertEqual(self.parsed(self.base)["scf_rolling_summary"]["trigger_delta_tokens"], 4096)
        before = {path: path.read_bytes() for path in [self.base, *self.cloud.iterdir()]
                  if path.suffix == ".toml"}
        self.assertEqual(HELPER.activate(self.base, self.cloud), [])
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_invalid_cloud_profile_aborts_before_any_write(self):
        bad = self.cloud / "gemini.config.toml"
        bad.write_text('model_provider = "not_gemini"\n', encoding="utf-8")
        before = self.base.read_bytes()
        with self.assertRaisesRegex(ValueError, "must select model_provider"):
            HELPER.activate(self.base, self.cloud)
        self.assertEqual(self.base.read_bytes(), before)
        self.assertEqual(list(self.cloud.glob("*.bak")), [])

    def test_nonlocal_base_rejected(self):
        self.base.write_text('model_provider = "gpt_api"\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "local4321"):
            HELPER.activate(self.base)
        self.assertEqual(list(self.base.parent.glob("*.bak")), [])

    def test_rejects_symlinked_config(self):
        other = self.base.parent / "real.toml"
        self.base.rename(other)
        try:
            self.base.symlink_to(other)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "not a symlink"):
            HELPER.activate(self.base)

    def test_invalid_toml_aborts_before_backup(self):
        self.base.write_text('model_provider = "local4321"\n[broken\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid UTF-8 TOML"):
            HELPER.activate(self.base)
        self.assertEqual(list(self.base.parent.glob("*.bak")), [])

    def test_base_only_activation(self):
        changed = HELPER.activate(self.base)
        self.assertEqual([path for path, _ in changed], [self.base])
        self.assertTrue(self.parsed(self.base)["scf_rolling_summary"]["enabled"])

    def test_base_write_failure_restores_previously_disabled_cloud_profiles(self):
        before = {path: path.read_bytes() for path in [self.base, *self.cloud.iterdir()]}
        actual_write = HELPER.atomic_write
        failed = False

        def fail_once(path, data, mode, uid, gid):
            nonlocal failed
            if path == self.base and not failed:
                failed = True
                raise OSError("simulated base write failure")
            actual_write(path, data, mode, uid, gid)

        with mock.patch.object(HELPER, "atomic_write", side_effect=fail_once):
            with self.assertRaisesRegex(OSError, "simulated base write failure"):
                HELPER.activate(self.base, self.cloud)
        self.assertEqual(before, {path: path.read_bytes() for path in before})


if __name__ == "__main__":
    unittest.main()
