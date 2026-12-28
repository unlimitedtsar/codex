#!/usr/bin/env python3
"""Harden the user-level SCF config without reading or printing credentials."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import json
import urllib.error
import urllib.request


home = pathlib.Path.home()
codex_home = pathlib.Path(os.environ.get("CODEX_HOME", home / ".codex"))
config_path = codex_home / "config.toml"
requirements_path = codex_home / "requirements.toml"
SCF_DEVELOPER_INSTRUCTIONS = """SCF local-model tool discipline:
- Never repeat an identical tool call with identical arguments after it succeeds unless its output explicitly requests a retry.
- Treat a structured tool result with done=true, or a successful final verification, as terminal: stop calling tools and provide the final response.
- After a tool error, use the error to change the next action; do not repeat the unchanged failing call more than once.
- Keep reasoning before each tool call concise and issue the tool promptly; never restate the full plan on every step.
- Keep direct shell-tool arguments under 2000 characters. For one-line edits, use a short sed command instead of generating a helper script. Use a helper script only when a genuinely multi-line edit requires it.
- Do not call a shell tool merely to echo or restate a value already returned by the previous tool; answer with that value directly.
- For coding tasks, inspect relevant files, make scoped edits, run the requested tests, fix failures, and review the final diff before answering.
"""


def fetch_local_json(path: str) -> dict | None:
    """Read non-secret llama.cpp metadata without ever logging credentials."""
    request = urllib.request.Request(f"http://127.0.0.1:4321{path}")
    api_key = os.environ.get("CODEX_SCF_LOCAL_API_KEY")
    if api_key:
        request.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            value = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def sync_local_model(text: str) -> str:
    """Keep the configured slug/catalog aligned with the loaded local model."""
    models = fetch_local_json("/v1/models")
    props = fetch_local_json("/props")
    data = models.get("data") if models else None
    model = data[0] if isinstance(data, list) and data else None
    slug = model.get("id") if isinstance(model, dict) else None
    settings = props.get("default_generation_settings") if props else None
    context_window = settings.get("n_ctx") if isinstance(settings, dict) else None

    if isinstance(slug, str) and slug:
        text = set_top_level(text, "model", json.dumps(slug))
    if isinstance(context_window, int) and context_window > 0:
        text = set_top_level(text, "model_context_window", str(context_window))

    catalog_match = re.search(r'(?m)^model_catalog_json\s*=\s*"([^"]+)"\s*$', text)
    if not catalog_match:
        return text
    catalog_path = pathlib.Path(os.path.expandvars(catalog_match.group(1))).expanduser()
    if not catalog_path.is_file():
        return text
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return text
    entries = catalog.get("models") if isinstance(catalog, dict) else None
    if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
        return text

    entry = entries[0]
    if isinstance(slug, str) and slug:
        entry["slug"] = slug
        entry["display_name"] = slug.removesuffix(".gguf").replace("-", " ")
    if isinstance(context_window, int) and context_window > 0:
        entry["context_window"] = context_window
        entry["max_context_window"] = context_window
        entry["auto_compact_token_limit"] = context_window * 84 // 100
    # This model reasons intrinsically. The local Responses adapter does not
    # accept Codex reasoning-effort/summary controls, so do not advertise them.
    entry["default_reasoning_level"] = None
    entry["supported_reasoning_levels"] = []
    entry["supports_reasoning_summary_parameter"] = False
    entry["default_reasoning_summary"] = "none"
    backup_once(catalog_path)
    catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return text


def backup_once(path: pathlib.Path) -> None:
    backup = path.with_name(path.name + ".codex-scf.bak")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)


def set_top_level(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^{re.escape(key)}\s*=.*$")
    if pattern.search(text):
        return pattern.sub(lambda _: f"{key} = {value}", text, count=1)
    first_table = re.search(r"(?m)^\[", text)
    offset = first_table.start() if first_table else len(text)
    return text[:offset].rstrip() + f"\n{key} = {value}\n\n" + text[offset:].lstrip()


def set_developer_instructions(text: str, instructions: str) -> str:
    """Replace the JSON-quoted value and repair the legacy multiline corruption."""
    lines = text.splitlines(keepends=True)
    start = next(
        (index for index, line in enumerate(lines) if re.match(r"^developer_instructions\s*=", line)),
        None,
    )
    replacement = "developer_instructions = " + json.dumps(instructions) + "\n"
    if start is None:
        return set_top_level(text, "developer_instructions", json.dumps(instructions))

    # A valid JSON/TOML basic string occupies one line. Older versions of this
    # script let re.sub interpret \n escapes and left the bullets as bare TOML.
    line = lines[start].rstrip("\r\n")
    if line.count('"') >= 2 and line.endswith('"'):
        lines[start] = replacement
        return "".join(lines)

    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].strip() == '"'),
        None,
    )
    if end is None:
        raise SystemExit("cannot safely repair malformed developer_instructions")
    lines[start : end + 1] = [replacement]
    return "".join(lines)


def set_table_key(text: str, table: str, key: str, value: str) -> str:
    header = re.search(rf"(?m)^\[{re.escape(table)}\]\s*$", text)
    if not header:
        return text.rstrip() + f"\n\n[{table}]\n{key} = {value}\n"
    body_start = header.end()
    next_header = re.search(r"(?m)^\[", text[body_start:])
    body_end = body_start + next_header.start() if next_header else len(text)
    body = text[body_start:body_end]
    pattern = re.compile(rf"(?m)^{re.escape(key)}\s*=.*$")
    if pattern.search(body):
        body = pattern.sub(f"{key} = {value}", body, count=1)
    else:
        body = body.rstrip() + f"\n{key} = {value}\n\n"
    return text[:body_start] + body + text[body_end:]


backup_once(config_path)
text = config_path.read_text(encoding="utf-8")
text = set_top_level(text, "check_for_update_on_startup", "false")
text = set_developer_instructions(text, SCF_DEVELOPER_INSTRUCTIONS)
text = set_table_key(text, "features", "daemon_auto_start", "true")
text = set_table_key(text, "features", "daemon_updates", "false")
text = set_table_key(
    text,
    "model_providers.deepseek_api",
    "name",
    '"DeepSeek Responses API"',
)
text = set_table_key(
    text,
    "model_providers.deepseek_api",
    "base_url",
    '"https://api.deepseek.com"',
)
text = set_table_key(
    text,
    "model_providers.gemini_api",
    "name",
    '"Gemini Responses Gateway"',
)
text = sync_local_model(text)
config_path.write_text(text, encoding="utf-8")
os.chmod(config_path, 0o600)

backup_once(requirements_path)
requirements_path.write_text("[features]\ndaemon_updates = false\n", encoding="utf-8")
os.chmod(requirements_path, 0o600)

profiles = {
    "gpt.config.toml": 'model_provider = "gpt_api"\nmodel = "gpt-6.1-sol"\n',
    "deepseek.config.toml": (
        'model_provider = "deepseek_api"\nmodel = "deepseek-flash"\n'
    ),
}
for name, contents in profiles.items():
    path = codex_home / name
    backup_once(path)
    path.write_text(contents, encoding="utf-8")
    os.chmod(path, 0o600)

print("SCF runtime policy configured; credentials were not read or printed.")
