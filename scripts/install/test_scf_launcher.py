"""Exercise the per-distro launcher without a real WSL package or API key."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest


LAUNCHER = pathlib.Path(__file__).with_name("codex-scf-launcher.sh")
BASH = (r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" and
        pathlib.Path(r"C:\Program Files\Git\bin\bash.exe").is_file() else shutil.which("bash"))


def fixture_launcher(root: pathlib.Path) -> pathlib.Path:
    """Use a private /etc equivalent so tests work after a real installation."""
    launcher = root / "codex-scf-launcher.sh"
    source = LAUNCHER.read_text(encoding="utf-8")
    assert source.count("/etc/codex-scf/shared-root") == 1
    launcher.write_text(source.replace("/etc/codex-scf/shared-root",
                                       str(root / "shared-root-file")), encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


@unittest.skipUnless(BASH, "bash is required")
class SharedLauncherTests(unittest.TestCase):
    def test_direct_launch_loads_local_env_and_forwards_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            home = root / "home"
            config = home / ".config" / "codex-scf"
            config.mkdir(parents=True)
            (config / "local.env").write_text(
                "CODEX_SCF_LOCAL_API_KEY=test-only-key\n", encoding="utf-8"
            )
            binary = root / "package" / "pkg" / "bin" / "codex"
            binary.parent.mkdir(parents=True)
            binary.write_text(
                '#!/usr/bin/env bash\n'
                '[[ "$CODEX_SCF_LOCAL_API_KEY" == "test-only-key" ]] || exit 3\n'
                '[[ "$1" == "two words" && "$2" == "--version" ]] || exit 4\n'
                'printf "LAUNCHED\\n"\n',
                encoding="utf-8",
            )
            binary.chmod(0o755)

            environment = os.environ.copy()
            environment.update(HOME=str(home), CODEX_SCF_SHARED_ROOT=str(binary.parents[2]))
            environment.pop("CODEX_SCF_LOCAL_API_KEY", None)
            result = subprocess.run(
                [BASH, str(fixture_launcher(root)), "two words", "--version"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "LAUNCHED\n")

    def test_missing_package_has_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            environment = os.environ.copy()
            environment.update(HOME=directory, CODEX_SCF_SHARED_ROOT=directory)
            result = subprocess.run(
                [BASH, str(fixture_launcher(root)), "--version"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("shared Codex binary is missing", result.stderr)

    def test_cloud_launch_does_not_require_local_env(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            binary = root / "pkg" / "bin" / "codex"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/usr/bin/env bash\nprintf "READY\\n"\n', encoding="utf-8")
            binary.chmod(0o755)
            environment = os.environ.copy()
            environment.update(HOME=str(root / "home"), CODEX_SCF_SHARED_ROOT=str(root))
            result = subprocess.run(
                [BASH, str(fixture_launcher(root)), "--version"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "READY\n")

    def test_upgrade_gate_blocks_new_launch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            binary = root / "pkg" / "bin" / "codex"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/usr/bin/env bash\nprintf "SHOULD_NOT_RUN\\n"\n', encoding="utf-8")
            binary.chmod(0o755)
            (root / ".upgrade-in-progress").write_text("test-token\n", encoding="utf-8")
            environment = os.environ.copy()
            environment.update(HOME=str(root / "home"), CODEX_SCF_SHARED_ROOT=str(root))
            result = subprocess.run([BASH, str(fixture_launcher(root)), "--version"], env=environment,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn("upgrade is in progress", result.stderr)
            self.assertNotIn("SHOULD_NOT_RUN", result.stdout)


if __name__ == "__main__":
    unittest.main()
