#!/usr/bin/env python3
"""Harden and configure the SCF llama-server launcher idempotently."""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import shutil
import sys
import hashlib


launcher = pathlib.Path(
    sys.argv[1]
    if len(sys.argv) > 1
    else pathlib.Path.home() / "start_llama_ministral3_8b_Reasoning.sh"
)
env_dir = pathlib.Path.home() / ".config" / "codex-scf"
env_path = env_dir / "local.env"
backup_path = launcher.with_name(launcher.name + ".codex-scf.bak")
asset_path = (
    pathlib.Path(__file__).resolve().parent
    / "assets"
    / "ministral-3-8b-reasoning-2512-chat-template.jinja"
)
template_path = env_dir / "ministral-3-8b-reasoning-2512-scf-compatible.jinja"
template_backup_path = template_path.with_name(template_path.name + ".codex-scf.bak")
template_sha256 = "8f73d82f061c3b8fd3ea131f30444290cf30d5e7d05e49abc030d5cd75099492"

if not asset_path.is_file():
    raise SystemExit(f"missing pinned official chat-template asset: {asset_path}")
asset_bytes = asset_path.read_bytes()
asset_hash = hashlib.sha256(asset_bytes).hexdigest()
if asset_hash != template_sha256:
    raise SystemExit(
        "pinned official chat-template hash mismatch: "
        f"expected {template_sha256}, got {asset_hash}"
    )
asset_text = asset_bytes.decode("utf-8")
required_template_markers = (
    "[AVAILABLE_TOOLS]",
    "[TOOL_CALLS]",
    "[TOOL_RESULTS]",
    "Read the developer role as system, as the tokenizer does.",
    "# HOW YOU SHOULD THINK AND ANSWER",
)
missing_markers = [marker for marker in required_template_markers if marker not in asset_text]
if missing_markers:
    raise SystemExit(
        "pinned official chat-template asset failed validation: "
        + ", ".join(missing_markers)
    )

# The pinned llama.cpp Jinja runtime predates two constructs used by the
# current Mistral template: keyword arguments in macro calls and a non-object
# sentinel used while probing tool capabilities. Derive the installed template
# mechanically while keeping the official asset byte-for-byte in this repo.
template_text = asset_text
default_prompt_condition_old = (
    "messages[0]['role'] not in ['system', 'developer'] and "
    "default_system_message != ''"
)
default_prompt_condition_new = (
    "messages[0]['role'] != 'system' and default_system_message != ''"
)
if template_text.count(default_prompt_condition_old) != 1:
    raise SystemExit("official template default-system condition changed unexpectedly")
template_text = template_text.replace(
    default_prompt_condition_old,
    default_prompt_condition_new,
    1,
)
tool_loop_old = """    {%- for tool in tools %}
        {%- set tool_function = tool['function'] %}
        {%- set description = tool_function['description'] if 'description' in tool_function else none %}
        {%- set parameters = tool_function['parameters'] if 'parameters' in tool_function else none %}
        {%- set ns_t.tools = ns_t.tools + [{'type': tool['type'] if 'type' in tool else 'function', 'function': {'name': tool_function['name'], 'description': description if description is not none else '', 'parameters': parameters if parameters is not none else {}}}] %}
    {%- endfor %}
"""
tool_loop_new = """    {%- for tool in tools %}
        {%- if tool is not none %}
            {%- set tool_function = tool['function'] %}
            {%- set description = tool_function['description'] if 'description' in tool_function else none %}
            {%- set parameters = tool_function['parameters'] if 'parameters' in tool_function else none %}
            {%- set ns_t.tools = ns_t.tools + [{'type': tool['type'] if 'type' in tool else 'function', 'function': {'name': tool_function['name'], 'description': description if description is not none else '', 'parameters': parameters if parameters is not none else {}}}] %}
        {%- endif %}
    {%- endfor %}
"""
if template_text.count(tool_loop_old) != 1:
    raise SystemExit("official template tool-normalization block changed unexpectedly")
template_text = template_text.replace(tool_loop_old, tool_loop_new, 1)
macro_call_replacements = {
    "render_content(content=user_content, context_name='user message content', supported_types_desc='text, image and image_url', support_thinking=false, support_images=true)":
        "render_content(user_content, 'user message content', 'text, image and image_url', false, true)",
    "render_content(content=message['content'], context_name='assistant message contents', supported_types_desc='text and thinking', support_thinking=true, support_images=false)":
        "render_content(message['content'], 'assistant message contents', 'text and thinking', true, false)",
    "render_content(content=message['content'], context_name='system message contents', supported_types_desc='text and thinking', support_thinking=true, support_images=false)":
        "render_content(message['content'], 'system message contents', 'text and thinking', true, false)",
}
for old_call, new_call in macro_call_replacements.items():
    if template_text.count(old_call) != 1:
        raise SystemExit(f"official template macro call changed unexpectedly: {old_call}")
    template_text = template_text.replace(old_call, new_call, 1)
template_bytes = template_text.encode("utf-8")

text = launcher.read_text(encoding="utf-8")
if not backup_path.exists():
    shutil.copy2(launcher, backup_path)
    os.chmod(backup_path, 0o600)

api_key_pattern = re.compile(
    r'(?m)^(?P<indent>[ \t]*)--api-key[ \t]+'
    r'(?P<value>[^ \t\\\r\n]+)[ \t]*\\[ \t]*\r?\n'
)
match = api_key_pattern.search(text)
value = None if match is None else match.group("value")
env_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chmod(env_dir, 0o700)
if value is None or value == '"$CODEX_SCF_LOCAL_API_KEY"':
    if not env_path.exists():
        raise SystemExit("launcher has no recoverable API key and local.env is missing")
else:
    env_path.write_text(
        "export CODEX_SCF_LOCAL_API_KEY=" + shlex.quote(value) + "\n",
        encoding="utf-8",
    )
    os.chmod(env_path, 0o600)

# Install a repository-pinned adaptation of Mistral's native template. Preserve
# the previous managed copy once, and also preserve the legacy template selected
# by the launcher before redirecting the launcher to the managed path.
if template_path.exists() and template_path.read_bytes() != template_bytes:
    if not template_backup_path.exists():
        shutil.copy2(template_path, template_backup_path)
        os.chmod(template_backup_path, 0o600)
template_path.write_bytes(template_bytes)
os.chmod(template_path, 0o644)

chat_template_pattern = re.compile(
    r"(?m)^(?P<indent>[ \t]*)--chat-template-file[ \t]+"
    r"(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^ \t\\\r\n]+)"
    r"[ \t]*\\[ \t]*$"
)
chat_template_match = chat_template_pattern.search(text)
if chat_template_match is None:
    raise SystemExit("launcher is missing the expected --chat-template-file flag")
legacy_template_value = shlex.split(chat_template_match.group("value"))[0]
legacy_template_path = pathlib.Path(
    os.path.expandvars(os.path.expanduser(legacy_template_value))
)
try:
    is_managed_template = legacy_template_path.resolve() == template_path.resolve()
except OSError:
    is_managed_template = False
if legacy_template_path.is_file() and not is_managed_template:
    legacy_backup = legacy_template_path.with_name(
        legacy_template_path.name + ".pre-official.codex-scf.bak"
    )
    if not legacy_backup.exists():
        shutil.copy2(legacy_template_path, legacy_backup)
        os.chmod(legacy_backup, 0o600)

template_line = (
    chat_template_match.group("indent")
    + "--chat-template-file "
    + shlex.quote(str(template_path))
    + " \\"
)
text = chat_template_pattern.sub(lambda _: template_line, text, count=1)

# llama.cpp supports LLAMA_API_KEY. Keep the secret out of the process
# command line, where process-listing tools would otherwise expose it.
text = api_key_pattern.sub("", text, count=1)
# Repair a blank line left by older revisions of this configurator. A blank
# line terminates a backslash-continued shell command and silently drops every
# server option that follows it.
text = re.sub(
    r"(?m)(\\[ \t]*\r?\n)(?:[ \t]*\r?\n)+(?=[ \t]*-{1,2}\S)",
    r"\1",
    text,
)

begin = "# >>> codex-scf managed auth >>>"
end = "# <<< codex-scf managed auth <<<"
managed = "\n".join(
    [
        begin,
        "set -euo pipefail",
        'readonly CODEX_SCF_ENV_FILE="$HOME/.config/codex-scf/local.env"',
        'if [ ! -r "$CODEX_SCF_ENV_FILE" ]; then',
        '    echo "ERROR: missing $CODEX_SCF_ENV_FILE" >&2',
        "    exit 1",
        "fi",
        '. "$CODEX_SCF_ENV_FILE"',
        ': "${CODEX_SCF_LOCAL_API_KEY:?CODEX_SCF_LOCAL_API_KEY is required}"',
        'export LLAMA_API_KEY="$CODEX_SCF_LOCAL_API_KEY"',
        "unset CODEX_SCF_LOCAL_API_KEY",
        end,
    ]
)
managed_pattern = re.compile(
    rf"(?ms)^{re.escape(begin)}$.*?^{re.escape(end)}$"
)
if managed_pattern.search(text):
    text = managed_pattern.sub(managed, text, count=1)
else:
    first_newline = text.find("\n")
    if first_newline < 0:
        raise SystemExit("launcher is missing a shebang line")
    text = text[: first_newline + 1] + managed + "\n" + text[first_newline + 1 :]

reasoning_line = "\n".join(
    ["  --reasoning-format deepseek \\", "  --reasoning-budget -1 \\"]
)
reasoning_pattern = re.compile(
    r"(?m)^\s*--reasoning-format\s+\S+\s*\\\n"
    r"(?:\s*--reasoning-budget\s+\S+\s*\\\n)?"
)
if reasoning_pattern.search(text):
    text = reasoning_pattern.sub(reasoning_line + "\n", text, count=1)
else:
    jinja_line = re.search(r"(?m)^\s*--jinja\s*\\$", text)
    if jinja_line is None:
        raise SystemExit("launcher is missing the expected --jinja flag")
    insert_at = jinja_line.end()
    text = text[:insert_at] + "\n" + reasoning_line + text[insert_at:]

# Bound a single response so a malformed or repetitive reasoning stream cannot
# occupy a llama.cpp slot indefinitely. Codex can still perform long tasks over
# many tool/result rounds; this only limits one model response.
prediction_line = "  --n-predict 2048 \\"
prediction_pattern = re.compile(
    r"(?m)^[ \t]*(?:-n|--n-predict|--predict)[ \t]+\S+[ \t]*\\$\n?"
)
text = prediction_pattern.sub("", text)
reasoning_budget_line = re.search(r"(?m)^\s*--reasoning-budget\s+\S+\s*\\$", text)
if reasoning_budget_line is None:
    raise SystemExit("launcher is missing the managed --reasoning-budget flag")
insert_at = reasoning_budget_line.end()
text = text[:insert_at] + "\n" + prediction_line + text[insert_at:]

temperature_pattern = re.compile(r"(?m)^(?P<indent>[ \t]*)--temp[ \t]+\S+[ \t]*\\$")
temperature_match = temperature_pattern.search(text)
if temperature_match is None:
    raise SystemExit("launcher is missing the expected --temp flag")
text = temperature_pattern.sub(
    lambda match: match.group("indent") + "--temp 0.7 \\",
    text,
    count=1,
)

launcher.write_text(text, encoding="utf-8")
os.chmod(launcher, 0o700)
os.chmod(env_path, 0o600)
print(
    "Configured SCF llama-server pinned official Ministral template, reasoning extraction, "
    "bounded per-response generation, and environment-based auth."
)
