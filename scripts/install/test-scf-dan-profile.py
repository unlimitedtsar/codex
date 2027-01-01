#!/usr/bin/env python3
"""Check that Dan discovers and counts tasks without a seeded answer."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import runpy
import secrets
import subprocess
import tempfile


def run_check(codex: str, timeout: int, project: Path, source: str, count: int) -> int:
    helpers = runpy.run_path(str(Path(__file__).with_name("test-scf-ministral-tooling.py")))
    command = [
        codex, "exec", "--json", "--sandbox", "read-only",
        "--approvals-reviewer", "auto-review", "--ephemeral",
        "--skip-git-repo-check", "-C", str(project),
        "Dan, hãy kiểm tra project này có bao nhiêu task trong danh sách công việc hiện tại. Nêu file nguồn.",
    ]
    try:
        result = subprocess.run(
            command,
            env=helpers["codex_environment"](),
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        stdout, stderr, returncode = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr or ""
        returncode = 124

    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    commands = []
    answers = []
    for event in events:
        item = event.get("item", {})
        if event.get("type") != "item.completed":
            continue
        if item.get("type") == "command_execution":
            commands.append(item.get("command", ""))
        elif item.get("type") == "agent_message":
            answers.append(item.get("text", ""))
    answer = answers[-1] if answers else ""
    print(f"exit={returncode}; tool_calls={len(commands)}; final_messages={len(answers)}")
    print(f"commands={commands}")
    if answer:
        print(f"answer={answer}")
    # Accept both "5 tasks" and natural Vietnamese such as "số nhiệm vụ là 5".
    # Remove the random filename first so digits in it cannot satisfy the count.
    reported = answer.replace(source, "")
    count_token = rf"(?<!\d){count}(?!\d)"
    quantity = re.search(
        rf"(?:{count_token}\s*(?:tasks?|nhiệm vụ)\b"
        rf"|\b(?:tasks?|nhiệm vụ)\b[^\n]{{0,80}}?{count_token})",
        reported,
        re.IGNORECASE,
    )
    passed = (
        returncode == 0
        and bool(commands)
        and any(source in command for command in commands)
        and source in answer
        and quantity is not None
    )
    if not passed:
        print(f"stderr_tail={stderr[-500:]}")
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--codex", default="codex-scf")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    count = 3 + secrets.randbelow(4)
    source = f"work_items_{secrets.token_hex(4)}.md"
    with tempfile.TemporaryDirectory(prefix="dan-profile-") as directory:
        project = Path(directory)
        (project / "README.md").write_text(
            f"Current project tasks are tracked in `{source}`.\n", encoding="utf-8"
        )
        (project / source).write_text(
            "# Current work\n\n"
            + "\n".join(f"- [ ] Task {index}" for index in range(1, count + 1))
            + "\n\n## Notes\nThis heading is not a task.\n",
            encoding="utf-8",
        )
        return run_check(args.codex, args.timeout, project, source, count)


if __name__ == "__main__":
    raise SystemExit(main())
