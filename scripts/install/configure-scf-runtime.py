#!/usr/bin/env python3
"""Merge SCF runtime defaults without copying secrets into the shared baseline."""

from __future__ import annotations

import os
import argparse
import datetime
import pathlib
import re
import shutil
import json
import tempfile
try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:
    import tomli as tomllib  # Python 3.10 (already present in Ubuntu-22.04)
import urllib.error
import urllib.request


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


def sync_local_model(text: str, catalog_path: pathlib.Path | None = None) -> str:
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

    if catalog_path is None:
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
    write_if_changed(catalog_path, json.dumps(catalog, indent=2) + "\n")
    return text


def backup_once(path: pathlib.Path) -> None:
    if not path.exists():
        return
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = path.with_name(f"{path.name}.codex-scf.{stamp}.{os.getpid()}.bak")
    shutil.copy2(path, backup)


def set_top_level(text: str, key: str, value: str) -> str:
    first_table = re.search(r"(?m)^\[", text)
    offset = first_table.start() if first_table else len(text)
    prelude, rest = text[:offset], text[offset:]
    pattern = re.compile(rf"(?m)^{re.escape(key)}\s*=.*$")
    if pattern.search(prelude):
        return pattern.sub(lambda _: f"{key} = {value}", prelude, count=1) + rest
    return prelude.rstrip() + f"\n{key} = {value}\n\n" + rest.lstrip()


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

    # A valid user-authored instruction block belongs to that distro. Do not
    # replace a custom persona merely because the shared runtime is reinstalled.
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        pass
    else:
        return text

    line = lines[start].rstrip("\r\n")
    triple = re.match(r"^developer_instructions\s*=\s*(\"\"\"|''')", line)
    if triple:
        delimiter = triple.group(1)
        end = start if line.count(delimiter) >= 2 else next(
            (index for index in range(start + 1, len(lines)) if lines[index].strip() == delimiter),
            None,
        )
        if end is None:
            raise SystemExit("cannot safely repair unclosed developer_instructions")
        lines[start : end + 1] = [replacement]
        return "".join(lines)

    # A valid JSON/TOML basic string occupies one line. Older versions of this
    # script let re.sub interpret \n escapes and left the bullets as bare TOML.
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


def set_table_default(text: str, table: str, key: str, value: str) -> str:
    """Add missing keys while retaining the user's provider overrides."""
    header = re.search(rf"(?m)^\[{re.escape(table)}\]\s*$", text)
    if header:
        body = text[header.end():]
        next_header = re.search(r"(?m)^\[", body)
        if re.search(rf"(?m)^{re.escape(key)}\s*=", body[:next_header.start() if next_header else None]):
            return text
    return set_table_key(text, table, key, value)


PROVIDER_DEFAULTS = {
    "local4321": {
        "name": "Local LLM 4321",
        "base_url": "http://127.0.0.1:4321/v1",
        "wire_api": "responses",
        "env_key": "CODEX_SCF_LOCAL_API_KEY",
        "requires_openai_auth": False,
        "supports_websockets": False,
    },
    "gpt_api": {
        "name": "GPT API",
        "base_url": "https://api.openai.com/v1",
        "wire_api": "responses",
        "env_key": "GPT_API_KEY",
        "requires_openai_auth": False,
        "supports_websockets": False,
    },
    "gemini_api": {
        "name": "Gemini Responses Gateway",
        "base_url": "https://gemini-gateway.example.invalid/v1",
        "wire_api": "responses",
        "env_key": "GEMINI_API_KEY",
        "requires_openai_auth": False,
        "supports_websockets": False,
    },
    "deepseek_api": {
        "name": "DeepSeek Responses API",
        "base_url": "https://api.deepseek.com",
        "wire_api": "responses",
        "env_key": "DEEPSEEK_API_KEY",
        "requires_openai_auth": False,
        "supports_websockets": False,
    },
}
PROFILES = {
    "gpt.config.toml": 'model_provider = "gpt_api"\nmodel = "gpt-6.1-sol"\n',
    "gemini.config.toml": 'model_provider = "gemini_api"\nmodel = "REPLACE_WITH_GEMINI_MODEL"\n',
    "deepseek.config.toml": 'model_provider = "deepseek_api"\nmodel = "deepseek-flash"\n',
}


def write_if_changed(path: pathlib.Path, contents: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == contents:
        os.chmod(path, 0o600)
        return
    backup_once(path)
    descriptor, temp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(contents)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def configure(codex_home: pathlib.Path, shared_root: pathlib.Path | None,
              model_override: str | None = None, provider_override: str | None = None) -> None:
    if provider_override is not None and provider_override not in PROVIDER_DEFAULTS:
        raise SystemExit("unsupported model provider")
    if model_override is not None and (not model_override or len(model_override) > 200 or
                                       re.search(r"[\x00-\x1f\x7f]", model_override)):
        raise SystemExit("invalid model name")
    codex_home.mkdir(parents=True, exist_ok=True)
    config_path = codex_home / "config.toml"
    requirements_path = codex_home / "requirements.toml"
    text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    # Store common nonsecret metadata separately; each distro owns its own
    # mutable config.toml, daemon socket, sessions and protected local.env.
    shared_config = shared_root / "config" if shared_root else None
    catalog_path = None
    provider_defaults = PROVIDER_DEFAULTS
    if shared_config:
        shared_config.mkdir(parents=True, exist_ok=True)
        defaults_path = shared_config / "provider-defaults.json"
        if not defaults_path.exists():
            defaults_path.write_text(json.dumps(PROVIDER_DEFAULTS, indent=2) + "\n", encoding="utf-8")
        provider_defaults = json.loads(defaults_path.read_text(encoding="utf-8"))
        if not isinstance(provider_defaults, dict) or set(provider_defaults) != set(PROVIDER_DEFAULTS) or any(
            name not in PROVIDER_DEFAULTS
            or not isinstance(values, dict)
            or set(values) != set(PROVIDER_DEFAULTS[name])
            or any(key not in PROVIDER_DEFAULTS[name] or type(value) is not type(PROVIDER_DEFAULTS[name][key])
                   for key, value in values.items())
            for name, values in provider_defaults.items()
        ):
            raise SystemExit("invalid shared provider-defaults.json")
        catalog_path = shared_config / "model_catalog.json"
        # Existing distro catalogs can contain arbitrary user text and custom
        # metadata. Do not copy them onto a cross-distro/shared Windows drive.
        # An administrator may install a reviewed shared catalog separately.
        initial_provider = provider_override or (tomllib.loads(text).get("model_provider", "local4321") if text else "local4321")
        if catalog_path.exists() and initial_provider == "local4321":
            text = set_top_level(text, "model_catalog_json", json.dumps(str(catalog_path)))

    text = set_top_level(text, "check_for_update_on_startup", "false")
    text = set_developer_instructions(text, SCF_DEVELOPER_INSTRUCTIONS)
    text = set_table_key(text, "features", "daemon_auto_start", "true")
    text = set_table_key(text, "features", "daemon_updates", "false")
    for provider, defaults in provider_defaults.items():
        for key, value in defaults.items():
            text = set_table_default(text, f"model_providers.{provider}", key, json.dumps(value))
    if provider_override is not None:
        text = set_top_level(text, "model_provider", json.dumps(provider_override))
    effective_provider = tomllib.loads(text).get("model_provider", "local4321")
    if effective_provider == "local4321" and (not shared_config or not (shared_config / "local-model.json").exists()):
        text = sync_local_model(text, catalog_path if catalog_path and catalog_path.exists() else None)
    if model_override is not None:
        text = set_top_level(text, "model", json.dumps(model_override))
    if shared_config:
        model_path = shared_config / "local-model.json"
        parsed = tomllib.loads(text)
        slug = parsed.get("model")
        context_window = parsed.get("model_context_window")
        if effective_provider == "local4321" and not model_path.exists() and isinstance(slug, str) and slug:
            model_path.write_text(json.dumps({
                "model": slug,
                "model_context_window": context_window if isinstance(context_window, int) else None,
            }, indent=2) + "\n", encoding="utf-8")
        if effective_provider == "local4321" and model_path.exists():
            shared_model = json.loads(model_path.read_text(encoding="utf-8"))
            if not isinstance(shared_model, dict) or not isinstance(shared_model.get("model"), str):
                raise SystemExit("invalid shared local-model.json")
            if model_override is not None and model_override != shared_model["model"]:
                raise SystemExit("requested local model conflicts with shared local-model.json")
            text = set_top_level(text, "model", json.dumps(shared_model["model"]))
            if isinstance(shared_model.get("model_context_window"), int):
                text = set_top_level(text, "model_context_window", str(shared_model["model_context_window"]))
    # Catch duplicate keys / malformed TOML before replacing a working config.
    tomllib.loads(text)
    write_if_changed(config_path, text)

    requirements = requirements_path.read_text(encoding="utf-8") if requirements_path.exists() else ""
    requirements = set_table_key(requirements, "features", "daemon_updates", "false")
    tomllib.loads(requirements)
    write_if_changed(requirements_path, requirements)

    for name, contents in PROFILES.items():
        canonical = None
        if shared_config:
            canonical = shared_config / "profiles" / name
            canonical.parent.mkdir(parents=True, exist_ok=True)
            if not canonical.exists():
                canonical.write_text(contents, encoding="utf-8")
            contents = canonical.read_text(encoding="utf-8")
            tomllib.loads(contents)
        profile = codex_home / name
        if not profile.exists():
            if profile.is_symlink():
                raise SystemExit(f"broken local profile link: {profile}")
            if canonical:
                if os.name == "nt":
                    write_if_changed(profile, contents)
                else:
                    profile.symlink_to(canonical)
            else:
                write_if_changed(profile, contents)
        elif profile.read_text(encoding="utf-8") != contents:
            print(f"Existing {name} differs from shared template; preserved local profile.")
        elif canonical and os.name != "nt" and (not profile.is_symlink() or profile.resolve() != canonical.resolve()):
            backup_once(profile)
            profile.unlink()
            profile.symlink_to(canonical)
    print("SCF runtime policy configured; credentials were not printed or shared.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared-root", type=pathlib.Path, help="common /mnt/d/wsl/codex-scf root")
    parser.add_argument("--model", help="explicit model for a fresh or existing distro")
    parser.add_argument("--model-provider", choices=tuple(PROVIDER_DEFAULTS), help="provider for --model")
    options = parser.parse_args()
    configure(pathlib.Path(os.environ.get("CODEX_HOME", pathlib.Path.home() / ".codex")),
              options.shared_root, options.model, options.model_provider)
