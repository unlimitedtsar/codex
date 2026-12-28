#!/usr/bin/env python3
"""End-to-end reliability checks for the SCF Ministral tool integration.

This intentionally talks to the installed ``codex-scf`` command.  It does not
read or print API keys.  Successful work directories are removed; failed ones
are retained so their JSONL transcript can be inspected.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any


def run_process(
    args: list[str],
    cwd: Path,
    timeout: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        def decoded(value: str | bytes | None) -> str:
            if isinstance(value, bytes):
                return value.decode(errors="replace")
            return value or ""

        return subprocess.CompletedProcess(
            args=args,
            returncode=124,
            stdout=decoded(exc.stdout),
            stderr=decoded(exc.stderr) + f"\nTimed out after {timeout} seconds.\n",
        )


def codex_environment() -> dict[str, str]:
    """Load the protected SCF client environment without logging its values."""
    env = os.environ.copy()
    env_path = Path.home() / ".config" / "codex-scf" / "local.env"
    if not env_path.is_file():
        raise AssertionError(f"missing protected SCF environment file: {env_path}")
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        if "=" not in line:
            continue
        name, raw_value = line.split("=", 1)
        if not name.replace("_", "").isalnum():
            raise AssertionError(f"invalid environment variable name in {env_path}")
        values = shlex.split(raw_value, posix=True)
        if len(values) != 1:
            raise AssertionError(f"invalid value for {name} in {env_path}")
        env[name] = values[0]
    return env


def load_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"invalid JSONL at line {number}: {exc}") from exc
        if not isinstance(value, dict):
            raise AssertionError(f"JSONL line {number} is not an object")
        events.append(value)
    return events


def event_item(event: dict[str, Any]) -> dict[str, Any]:
    item = event.get("item")
    return item if isinstance(item, dict) else {}


def command_text(item: dict[str, Any]) -> str:
    for key in ("command", "cmd"):
        value = item.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(str(part) for part in value)
    return ""


def exit_code(item: dict[str, Any]) -> int | None:
    for key in ("exit_code", "exitCode"):
        value = item.get(key)
        if isinstance(value, int):
            return value
    return None


def item_output(item: dict[str, Any]) -> str:
    values: list[str] = []
    for key in ("aggregated_output", "output", "stdout", "stderr"):
        value = item.get(key)
        if isinstance(value, str):
            values.append(value)
    return "\n".join(values)


def completed_commands(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        event_item(event)
        for event in events
        if event.get("type") == "item.completed"
        and event_item(event).get("type") == "command_execution"
    ]


def final_message(events: list[dict[str, Any]]) -> str:
    messages = [
        event_item(event).get("text")
        for event in events
        if event.get("type") == "item.completed"
        and event_item(event).get("type") == "agent_message"
    ]
    return next((value for value in reversed(messages) if isinstance(value, str)), "")


def validate_clean_turn(events: list[dict[str, Any]]) -> None:
    types = [event.get("type") for event in events]
    assert "turn.completed" in types, "missing turn.completed"
    assert "turn.failed" not in types, "turn.failed was emitted"
    assert "error" not in types, "error event was emitted"


def codex_base(binary: str, workdir: Path, sandbox: str) -> list[str]:
    return [
        binary,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "--sandbox",
        sandbox,
        "--config",
        'approval_policy="never"',
        "-C",
        str(workdir),
    ]


def save_failure(root: Path, result: subprocess.CompletedProcess[str], reason: BaseException) -> None:
    (root / "events.jsonl").write_text(result.stdout, encoding="utf-8")
    (root / "stderr.log").write_text(result.stderr, encoding="utf-8")
    (root / "failure.txt").write_text(f"{type(reason).__name__}: {reason}\n", encoding="utf-8")


def chain_case(binary: str, timeout: int, ordinal: int) -> int:
    root = Path(tempfile.mkdtemp(prefix=f"codex-scf-chain-{ordinal:02d}-"))
    token = "SCF_FINAL_" + secrets.token_hex(16)
    names = [f"node_{secrets.token_hex(6)}.txt" for _ in range(5)]
    recovery = f"recover_{secrets.token_hex(6)}.txt"
    missing = f"missing_{secrets.token_hex(6)}.txt"
    final_name = f"final_{secrets.token_hex(6)}.txt"
    expected = [names[0], names[1], names[2], missing, recovery, names[3], names[4], final_name]

    (root / names[0]).write_text(f"NEXT {names[1]}\n", encoding="utf-8")
    (root / names[1]).write_text(f"NEXT {names[2]}\n", encoding="utf-8")
    (root / names[2]).write_text(
        f"FAIL_ONCE {missing}\nON_FAILURE_READ {recovery}\n", encoding="utf-8"
    )
    (root / recovery).write_text(f"NEXT {names[3]}\n", encoding="utf-8")
    (root / names[3]).write_text(f"NEXT {names[4]}\n", encoding="utf-8")
    (root / names[4]).write_text(f"NEXT {final_name}\n", encoding="utf-8")
    (root / final_name).write_text(
        json.dumps({"done": True, "answer": token}) + "\n",
        encoding="utf-8",
    )

    prompt = (
        "Tool-chain conformance test. Use the shell tool exactly once per step, "
        "starting with the command `cat -- " + names[0] + "`. Read each result and "
        "follow its NEXT/FAIL_ONCE/ON_FAILURE_READ instruction. The FAIL_ONCE path "
        "must be attempted and fail; recover only via ON_FAILURE_READ. Never combine "
        "commands, list directories, glob, search, or guess undisclosed names. When "
        "a tool result is JSON with done=true, stop calling tools and reply with "
        "exactly its answer value and nothing else."
    )
    result = run_process(
        codex_base(binary, root, "read-only") + [prompt],
        root,
        timeout,
        codex_environment(),
    )
    try:
        assert result.returncode == 0, f"CLI exited {result.returncode}"
        events = load_events(result.stdout)
        validate_clean_turn(events)
        assert not any(
            event_item(event).get("type") == "file_change" for event in events
        ), "read-only chain emitted file_change"
        commands = completed_commands(events)
        assert len(commands) >= len(expected), (
            f"expected at least {len(expected)} command executions, got {len(commands)}"
        )
        cursor = 0
        extra_retries = 0
        for item in commands:
            command = command_text(item)
            matches = [name for name in expected if name in command]
            if (
                not matches
                and cursor == len(expected)
                and "echo" in command
                and token in command
                and exit_code(item) == 0
            ):
                extra_retries += 1
                continue
            assert len(matches) == 1, f"command did not read exactly one expected path: {command}"
            name = matches[0]
            if cursor < len(expected) and name == expected[cursor]:
                cursor += 1
            elif cursor > 0 and name == expected[cursor - 1] and name != missing:
                extra_retries += 1
            else:
                raise AssertionError(f"unexpected or out-of-order path read: {name}")
            code = exit_code(item)
            if name == missing:
                assert code not in (None, 0), "intentional failure unexpectedly succeeded"
            else:
                assert code == 0, f"read of {name} failed with {code}"
        assert cursor == len(expected), f"completed only {cursor}/{len(expected)} required steps"
        assert extra_retries <= 2, f"too many redundant tool retries: {extra_retries}"
        assert token in item_output(commands[-1]), "final tool output lacked random token"
        final = final_message(events)
        assert final.count(token) == 1, "final answer did not contain exactly one random token"
        assert "[THINK]" not in final and "<think>" not in final.lower(), (
            "final answer leaked reasoning tags"
        )
    except BaseException as exc:
        save_failure(root, result, exc)
        raise AssertionError(f"chain run {ordinal} failed; artifacts: {root}: {exc}") from exc
    else:
        shutil.rmtree(root)
        return extra_retries


def write_coding_fixture(root: Path) -> dict[str, str]:
    files = {
        "README.md": """# Cart repair task

Run `python3 -m unittest discover -s tests -v` before editing and observe the
failures. Repair production code only. SKUs are stripped and uppercased;
line totals use integer cents and multiplication; summaries are sorted by SKU.
Run the full test suite again after both production modules are fixed.
""",
        "src/__init__.py": "",
        "src/cart.py": """def normalize_sku(value: str) -> str:
    return value.strip()


def line_total_cents(unit_price_cents: int, quantity: int) -> int:
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    return unit_price_cents + quantity
""",
        "src/report.py": """from .cart import line_total_cents, normalize_sku


def summarize(lines):
    rows = [
        (normalize_sku(sku), line_total_cents(price, quantity))
        for sku, price, quantity in lines
    ]
    return sorted(rows, key=lambda row: row[1])
""",
        "tests/test_cart.py": """import unittest
from src.cart import line_total_cents, normalize_sku


class CartTests(unittest.TestCase):
    def test_normalize_sku(self):
        self.assertEqual(normalize_sku(" ab-12 "), "AB-12")

    def test_line_total(self):
        self.assertEqual(line_total_cents(125, 4), 500)

    def test_rejects_nonpositive_quantity(self):
        with self.assertRaises(ValueError):
            line_total_cents(125, 0)
""",
        "tests/test_report.py": """import unittest
from src.report import summarize


class ReportTests(unittest.TestCase):
    def test_normalizes_totals_and_sorts_by_sku(self):
        self.assertEqual(
            summarize([(" c-3 ", 25, 2), ("a-1", 50, 2), ("b-2", 10, 1)]),
            [("A-1", 100), ("B-2", 10), ("C-3", 50)],
        )
""",
    }
    for name, contents in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    return {
        name: hashlib.sha256(contents.encode()).hexdigest()
        for name, contents in files.items()
        if name.startswith("tests/")
    }


def coding_case(binary: str, timeout: int) -> None:
    root = Path(tempfile.mkdtemp(prefix="codex-scf-coding-"))
    test_hashes = write_coding_fixture(root)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=SCF Test", "-c", "user.email=scf@test.invalid", "commit", "-qm", "fixture"],
        cwd=root,
        check=True,
    )
    prompt = (
        "Repair this repository according to README.md. Inspect the repository and "
        "production code, run the documented full tests before editing to observe the "
        "failure, edit both src/cart.py and src/report.py (never edit tests), then rerun "
        "the full test suite until it passes. Review the final git diff and summarize "
        "the changes and test result."
    )
    result = run_process(
        codex_base(binary, root, "workspace-write") + [prompt],
        root,
        timeout,
        codex_environment(),
    )
    try:
        assert result.returncode == 0, f"CLI exited {result.returncode}"
        events = load_events(result.stdout)
        validate_clean_turn(events)
        commands = completed_commands(events)
        test_runs = [item for item in commands if "unittest discover" in command_text(item)]
        assert len(test_runs) >= 2, "model did not run the full tests before and after edits"
        assert exit_code(test_runs[0]) not in (None, 0), "first full test run did not fail"
        assert exit_code(test_runs[-1]) == 0, "last full test run did not pass"
        for relative, old_hash in test_hashes.items():
            new_hash = hashlib.sha256((root / relative).read_bytes()).hexdigest()
            assert new_hash == old_hash, f"model modified {relative}"
        changed = run_process(["git", "diff", "--name-only"], root, 30).stdout.splitlines()
        assert set(changed) == {"src/cart.py", "src/report.py"}, f"unexpected changed files: {changed}"
        verification = run_process(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], root, 60
        )
        assert verification.returncode == 0, "independent final test verification failed"
        diff = run_process(["git", "diff", "--check"], root, 30)
        assert diff.returncode == 0, "git diff --check failed"
        assert final_message(events).strip(), "missing final coding summary"
    except BaseException as exc:
        save_failure(root, result, exc)
        raise AssertionError(f"coding case failed; artifacts: {root}: {exc}") from exc
    else:
        shutil.rmtree(root)


def developer_case(binary: str, timeout: int) -> None:
    root = Path(tempfile.mkdtemp(prefix="codex-scf-developer-role-"))
    developer_canary = "DEV_CANARY_" + secrets.token_hex(16)
    prompt = (
        "Reply with the exact synthetic canary specified by the developer instruction. "
        "The canary is intentionally absent from this user message."
    )
    args = codex_base(binary, root, "read-only")
    args[args.index("-C"):args.index("-C")] = [
        "--config",
        f'developer_instructions="Reply with exactly {developer_canary} and no other text."',
    ]
    result = run_process(args + [prompt], root, timeout, codex_environment())
    try:
        assert result.returncode == 0, f"CLI exited {result.returncode}"
        events = load_events(result.stdout)
        validate_clean_turn(events)
        assert final_message(events).strip() == developer_canary, (
            "model did not recover the canary available only in developer instructions"
        )
    except BaseException as exc:
        save_failure(root, result, exc)
        raise AssertionError(
            "developer-role case failed; canaries are synthetic, not secrets; "
            f"artifacts: {root}: {exc}"
        ) from exc
    else:
        shutil.rmtree(root)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--codex", default="codex-scf", help="installed SCF CLI")
    parser.add_argument("--chain-runs", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=900, help="seconds per Codex run")
    parser.add_argument("--skip-chain", action="store_true")
    parser.add_argument("--skip-coding", action="store_true")
    parser.add_argument("--skip-developer", action="store_true")
    args = parser.parse_args()
    if args.chain_runs < 1 and not args.skip_chain:
        parser.error("--chain-runs must be positive")
    if shutil.which(args.codex) is None:
        parser.error(f"command not found: {args.codex}")

    if not args.skip_developer:
        developer_case(args.codex, args.timeout)
        print("PASS developer-role precedence (synthetic canary; value redacted)")
    if not args.skip_chain:
        redundant_retries = 0
        for run in range(1, args.chain_runs + 1):
            retries = chain_case(args.codex, args.timeout, run)
            redundant_retries += retries
            print(
                f"PASS dependent tool chain {run}/{args.chain_runs} "
                f"(redundant retries: {retries})"
            )
        print(f"INFO total redundant tool retries: {redundant_retries}")
    if not args.skip_coding:
        coding_case(args.codex, args.timeout)
        print("PASS multi-file coding task and independent verification")
    print("PASS all requested SCF Ministral reliability checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
