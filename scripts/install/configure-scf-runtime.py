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
from scf_model_catalog import MODEL_SLUG, seed_if_missing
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


def sync_local_model(text: str) -> str:
    """Discover the loaded local model without mutating an existing catalog."""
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


def set_developer_instructions(text: str, instructions: str, overwrite_valid: bool = False) -> str:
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
        if not overwrite_valid:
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
    if ((line.count('"') >= 2 and line.endswith('"'))
            or (line.count("'") >= 2 and line.endswith("'"))):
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
CLOUD_PROFILES = {
    "gpt.config.toml": ("gpt_api", "gpt-6.1-sol"),
    "gemini.config.toml": ("gemini_api", "REPLACE_WITH_GEMINI_MODEL"),
    "deepseek.config.toml": ("deepseek_api", "deepseek-flash"),
}


def ensure_cloud_provider_profile(text: str, provider: str, model: str,
                                  defaults: dict[str, object]) -> str:
    """Keep the selected cloud model and provider settings in one profile."""
    if not text:
        text = f'model_provider = {json.dumps(provider)}\nmodel = {json.dumps(model)}\n'
    parsed = tomllib.loads(text)
    if parsed.get("model_provider") != provider:
        raise SystemExit(f"cloud profile must select {provider}")
    for key, value in defaults.items():
        text = set_table_default(text, f"model_providers.{provider}", key, json.dumps(value))
    tomllib.loads(text)
    return text


def remove_legacy_cloud_provider_tables(text: str, defaults: dict,
                                        profile_providers: dict[str, dict],
                                        keep_provider: str | None = None) -> str:
    """Remove only duplicate cloud tables; never silently override custom endpoints."""
    for provider in profile_providers:
        if provider == keep_provider:
            continue
        pattern = re.compile(rf"(?m)^\[model_providers\.{re.escape(provider)}\][ \t]*$")
        match = pattern.search(text)
        if not match:
            continue
        next_table = re.search(r"(?m)^\[", text[match.end():])
        end = match.end() + next_table.start() if next_table else len(text)
        if next_table and re.match(rf"\[model_providers\.{re.escape(provider)}\.",
                                   text[match.end() + next_table.start():]):
            raise SystemExit(f"nested custom {provider} settings need manual migration")
        block = text[match.start():end]
        old_table = tomllib.loads(block)["model_providers"][provider]
        if old_table != defaults[provider] and old_table != profile_providers[provider]:
            raise SystemExit(
                f"custom {provider} settings differ from the shared profile; "
                "move them into the profile or reconcile distros before setup"
            )
        text = text[:match.start()].rstrip() + "\n\n" + text[end:].lstrip("\n")
    tomllib.loads(text)
    return text


def prepare_cloud_profiles(codex_home: pathlib.Path, shared_config: pathlib.Path | None,
                           provider_defaults: dict) -> dict[str, dict]:
    """Make each cloud profile the effective home for its model and endpoint."""
    active_providers = {}
    for filename, (provider, model) in CLOUD_PROFILES.items():
        canonical = shared_config / "profiles" / filename if shared_config else None
        if canonical:
            canonical.parent.mkdir(parents=True, exist_ok=True)
            if canonical.is_symlink():
                raise SystemExit(f"refusing symlinked shared cloud profile: {canonical}")
            current = canonical.read_text(encoding="utf-8") if canonical.exists() else ""
            contents = ensure_cloud_provider_profile(current, provider, model,
                                                     provider_defaults[provider])
            write_if_changed(canonical, contents)
        else:
            contents = ensure_cloud_provider_profile("", provider, model,
                                                     provider_defaults[provider])
        local = codex_home / filename
        if local.is_symlink():
            if canonical is None or local.resolve() != canonical.resolve():
                raise SystemExit(f"cloud profile link points elsewhere: {local}")
        elif not local.exists():
            if canonical and os.name != "nt":
                local.symlink_to(canonical)
            else:
                write_if_changed(local, contents)
        else:
            local_text = local.read_text(encoding="utf-8")
            if local_text != contents:
                local_contents = ensure_cloud_provider_profile(
                    local_text, provider, model,
                    tomllib.loads(contents)["model_providers"][provider])
                write_if_changed(local, local_contents)
                if local_contents != contents:
                    print(f"Existing {filename} differs from shared template; preserved local profile.")
            elif canonical and os.name != "nt":
                backup_once(local)
                local.unlink()
                local.symlink_to(canonical)
        active_providers[provider] = tomllib.loads(local.read_text(encoding="utf-8"))[
            "model_providers"][provider]
    return active_providers


def register_agent_profiles(codex_home: pathlib.Path, shared_root: pathlib.Path) -> None:
    """Expose shared agent personas as selectable, non-default Codex profiles."""
    profiles_root = shared_root / "profiles"
    if not profiles_root.is_dir():
        return
    for profile_dir in sorted(profiles_root.iterdir()):
        if not profile_dir.is_dir() or not (profile_dir / "profile.toml").is_file():
            continue
        metadata = tomllib.loads((profile_dir / "profile.toml").read_text(encoding="utf-8"))
        name = metadata.get("name")
        filename = metadata.get("instructions_file")
        if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name)
                or name != profile_dir.name or name in {"gpt", "gemini", "deepseek"}
                or not isinstance(filename, str) or pathlib.Path(filename).name != filename):
            raise SystemExit(f"invalid agent profile metadata: {profile_dir}")
        instructions_path = profile_dir / filename
        if not instructions_path.is_file() or instructions_path.is_symlink():
            raise SystemExit(f"missing or symlinked agent instructions: {instructions_path}")
        instructions = instructions_path.read_text(encoding="utf-8").strip()
        if not instructions:
            raise SystemExit(f"empty agent instructions: {instructions_path}")
        combined = SCF_DEVELOPER_INSTRUCTIONS.strip() + "\n\n" + instructions
        contents = ("# Generated from profiles/" + name + "/" + filename + "; rerun SCF setup after edits.\n"
                    + "developer_instructions = " + json.dumps(combined, ensure_ascii=True) + "\n")
        tomllib.loads(contents)
        canonical = shared_root / "config" / "profiles" / f"{name}.config.toml"
        canonical.parent.mkdir(parents=True, exist_ok=True)
        if canonical.is_symlink() or (canonical.exists() and not canonical.read_text(encoding="utf-8").startswith(
                "# Generated from profiles/" + name + "/")):
            raise SystemExit(f"refusing to replace non-generated agent profile: {canonical}")
        write_if_changed(canonical, contents)
        local = codex_home / canonical.name
        if local.is_symlink():
            if local.resolve() != canonical.resolve():
                raise SystemExit(f"agent profile link points elsewhere: {local}")
        elif local.exists():
            if local.read_text(encoding="utf-8") != contents:
                if os.name == "nt" and local.read_text(encoding="utf-8").startswith(
                        "# Generated from profiles/" + name + "/"):
                    write_if_changed(local, contents)
                else:
                    raise SystemExit(f"existing agent profile differs; preserved: {local}")
        elif os.name == "nt":
            write_if_changed(local, contents)
        else:
            local.symlink_to(canonical)


def default_agent_name(shared_root: pathlib.Path) -> str | None:
    selector = shared_root / "config" / "default-agent-profile.json"
    if not selector.exists():
        return None
    if selector.is_symlink():
        raise SystemExit(f"refusing symlinked default agent selector: {selector}")
    data = json.loads(selector.read_text(encoding="utf-8"))
    name = data.get("name") if isinstance(data, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
        raise SystemExit(f"invalid default agent selector: {selector}")
    return name


def apply_default_agent(codex_home: pathlib.Path, shared_root: pathlib.Path,
                        name: str, force: bool = False) -> bool:
    """Put the selected persona in base config so bare codex-scf uses it."""
    canonical = shared_root / "config" / "profiles" / f"{name}.config.toml"
    if not canonical.is_file() or canonical.is_symlink():
        raise SystemExit(f"default agent profile is not registered: {canonical}")
    instructions = tomllib.loads(canonical.read_text(encoding="utf-8")).get("developer_instructions")
    if not isinstance(instructions, str) or not instructions:
        raise SystemExit(f"default agent has no developer instructions: {canonical}")
    config_path = codex_home / "config.toml"
    if not config_path.is_file() or config_path.is_symlink():
        raise SystemExit(f"missing or symlinked distro config: {config_path}")
    original = config_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(original)
    marker_pattern = re.compile(r"(?m)^# codex-scf-default-agent: ([a-z][a-z0-9_-]{0,63})[ \t]*$")
    marker = marker_pattern.search(original)
    existing = parsed.get("developer_instructions")
    if not force and marker is None and existing != SCF_DEVELOPER_INSTRUCTIONS and existing != instructions:
        print(f"Custom developer_instructions preserved in {config_path}; default agent not applied.")
        return False
    updated = set_developer_instructions(original, instructions, overwrite_valid=True)
    marker_line = f"# codex-scf-default-agent: {name}"
    if marker:
        updated = marker_pattern.sub(marker_line, updated, count=1)
    else:
        updated = marker_line + "\n" + updated
    tomllib.loads(updated)
    write_if_changed(config_path, updated)
    return True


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
        if shared_root.is_symlink() or shared_config.is_symlink():
            raise SystemExit("refusing symlinked shared root or config directory")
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
        if catalog_path.is_symlink():
            raise SystemExit(f"refusing symlinked shared model catalog: {catalog_path}")

    active_cloud_providers = prepare_cloud_profiles(codex_home, shared_config, provider_defaults)

    text = set_top_level(text, "check_for_update_on_startup", "false")
    text = set_developer_instructions(text, SCF_DEVELOPER_INSTRUCTIONS)
    text = set_table_key(text, "features", "daemon_auto_start", "true")
    text = set_table_key(text, "features", "daemon_updates", "false")
    selected_provider = provider_override or tomllib.loads(text).get("model_provider", "local4321")
    for key, value in provider_defaults["local4321"].items():
        text = set_table_default(text, "model_providers.local4321", key, json.dumps(value))
    text = remove_legacy_cloud_provider_tables(text, provider_defaults, active_cloud_providers,
                                               keep_provider=selected_provider)
    if selected_provider in active_cloud_providers:
        current = tomllib.loads(text).get("model_providers", {}).get(selected_provider)
        if current is not None and current != provider_defaults[selected_provider] and current != active_cloud_providers[selected_provider]:
            raise SystemExit(f"custom default {selected_provider} settings need manual migration")
        for key, value in active_cloud_providers[selected_provider].items():
            text = set_table_key(text, f"model_providers.{selected_provider}", key, json.dumps(value))
    if provider_override is not None:
        text = set_top_level(text, "model_provider", json.dumps(provider_override))
    effective_provider = tomllib.loads(text).get("model_provider", "local4321")
    if effective_provider == "local4321" and (not shared_config or not (shared_config / "local-model.json").exists()):
        text = sync_local_model(text)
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
        parsed = tomllib.loads(text)
        if (effective_provider == "local4321" and catalog_path is not None
                and "model_catalog_json" not in parsed):
            slug = parsed.get("model")
            if slug == MODEL_SLUG:
                context_window = parsed.get("model_context_window")
                seed_if_missing(catalog_path, slug,
                                context_window if type(context_window) is int and context_window > 0 else None)
            if catalog_path.is_file():
                catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
                entries = catalog.get("models") if isinstance(catalog, dict) else None
                if isinstance(entries, list) and any(
                        isinstance(entry, dict) and entry.get("slug") == slug for entry in entries):
                    text = set_top_level(text, "model_catalog_json", json.dumps(str(catalog_path)))
    # Catch duplicate keys / malformed TOML before replacing a working config.
    tomllib.loads(text)
    write_if_changed(config_path, text)

    requirements = requirements_path.read_text(encoding="utf-8") if requirements_path.exists() else ""
    requirements = set_table_key(requirements, "features", "daemon_updates", "false")
    tomllib.loads(requirements)
    write_if_changed(requirements_path, requirements)

    if shared_root:
        register_agent_profiles(codex_home, shared_root)
        selected_agent = default_agent_name(shared_root)
        if selected_agent:
            apply_default_agent(codex_home, shared_root, selected_agent)
    print("SCF runtime policy configured; credentials were not printed or shared.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared-root", type=pathlib.Path, help="common /mnt/d/wsl/codex-scf root")
    parser.add_argument("--register-agent-profiles-only", action="store_true",
                        help="register shared agent profiles without changing other runtime settings")
    parser.add_argument("--set-default-agent", metavar="NAME",
                        help="make a registered shared agent the default in this distro and future setups")
    parser.add_argument("--model", help="explicit model for a fresh or existing distro")
    parser.add_argument("--model-provider", choices=tuple(PROVIDER_DEFAULTS), help="provider for --model")
    options = parser.parse_args()
    codex_home = pathlib.Path(os.environ.get("CODEX_HOME", pathlib.Path.home() / ".codex"))
    if options.register_agent_profiles_only or options.set_default_agent:
        if options.shared_root is None or options.model or options.model_provider or (
                options.register_agent_profiles_only and options.set_default_agent):
            parser.error("agent profile commands need --shared-root and no model overrides")
        register_agent_profiles(codex_home, options.shared_root)
        if options.set_default_agent:
            name = options.set_default_agent
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
                parser.error("invalid agent profile name")
            apply_default_agent(codex_home, options.shared_root, name, force=True)
            selector = options.shared_root / "config" / "default-agent-profile.json"
            write_if_changed(selector, json.dumps({"name": name}, indent=2) + "\n")
        else:
            selected_agent = default_agent_name(options.shared_root)
            if selected_agent:
                apply_default_agent(codex_home, options.shared_root, selected_agent)
    else:
        configure(codex_home, options.shared_root, options.model, options.model_provider)
