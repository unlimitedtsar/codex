#!/usr/bin/env python3
"""Opt in a local SCF config to rolling summaries without replacing user settings."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 in older WSL distros
    import tomli as tomllib


DEFAULTS = {
    "trigger_delta_tokens": 8192,
    "summary_max_tokens": 2048,
    "tail_budget_tokens": 13000,
    "request_cap_tokens": 377000,
}
CLOUD_PROFILES = {
    "gpt.config.toml": "gpt_api",
    "gemini.config.toml": "gemini_api",
    "deepseek.config.toml": "deepseek_api",
}
TABLE = "scf_rolling_summary"
HEADER = re.compile(r"(?m)^\[scf_rolling_summary\][ \t]*(?:\#[^\n]*)?\r?$")


def regular_file(path: Path) -> None:
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular config file, not a symlink: {path}")


def parse_config(path: Path) -> tuple[bytes, dict]:
    regular_file(path)
    data = path.read_bytes()
    try:
        parsed = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Invalid UTF-8 TOML in {path}: {exc}") from exc
    return data, parsed


def update_table(text: str, enabled: bool, defaults: bool) -> str:
    match = HEADER.search(text)
    if match is None:
        if TABLE in tomllib.loads(text):
            raise ValueError("Unsupported spelling or shape of [scf_rolling_summary]")
        values = [f"enabled = {str(enabled).lower()}"]
        if defaults:
            values.extend(f"{key} = {value}" for key, value in DEFAULTS.items())
        return text.rstrip("\r\n") + "\n\n[scf_rolling_summary]\n" + "\n".join(values) + "\n"

    next_header = re.search(r"(?m)^\[", text[match.end():])
    end = match.end() + next_header.start() if next_header else len(text)
    body = text[match.end():end]
    values = {"enabled": str(enabled).lower()}
    if defaults:
        values.update({key: str(value) for key, value in DEFAULTS.items()})
    for key, value in values.items():
        line = re.compile(rf"(?m)^(?P<indent>[ \t]*){re.escape(key)}[ \t]*=[^\n]*$")
        if key != "enabled" and line.search(body):
            continue  # Preserve deliberate per-distro numeric tuning.
        if line.search(body):
            body = line.sub(lambda m: f"{m.group('indent')}{key} = {value}", body, count=1)
        else:
            body = body.rstrip("\r\n") + f"\n{key} = {value}\n"
    return text[:match.end()] + body + text[end:]


def preserve_metadata(descriptor: int, path: Path, mode: int, uid: int, gid: int) -> None:
    if hasattr(os, "fchmod"):
        os.fchmod(descriptor, mode)
    else:
        os.chmod(path, mode)
    metadata = os.fstat(descriptor)
    if hasattr(os, "fchown") and (metadata.st_uid, metadata.st_gid) != (uid, gid):
        os.fchown(descriptor, uid, gid)


def atomic_write(path: Path, data: bytes, mode: int, uid: int, gid: int) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            preserve_metadata(stream.fileno(), Path(temporary), mode, uid, gid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        regular_file(path)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def activate(base_config: Path, cloud_profiles_dir: Path | None = None) -> list[tuple[Path, Path]]:
    paths = []
    if cloud_profiles_dir is not None:
        if cloud_profiles_dir.is_symlink() or not cloud_profiles_dir.is_dir():
            raise ValueError(f"Expected a real cloud profile directory: {cloud_profiles_dir}")
        paths.extend((cloud_profiles_dir / name, provider, False)
                     for name, provider in CLOUD_PROFILES.items())
    # Disable cloud profiles first. Only then enable the base local provider.
    paths.append((base_config, "local4321", True))

    changes: list[tuple[Path, bytes, bytes, int, int, int]] = []
    for path, provider, local in paths:
        original, parsed = parse_config(path)
        if parsed.get("model_provider") != provider:
            raise ValueError(f"{path} must select model_provider = {provider!r}")
        revised = update_table(original.decode("utf-8"), enabled=local, defaults=local).encode("utf-8")
        try:
            checked = tomllib.loads(revised.decode("utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"Rolling-summary update would invalidate {path}: {exc}") from exc
        table = checked.get(TABLE)
        if not isinstance(table, dict) or table.get("enabled") is not local:
            raise ValueError(f"Could not set {TABLE}.enabled safely in {path}")
        if local:
            limits = {key: table.get(key) for key in DEFAULTS}
            if any(type(value) is not int or value <= 0 for value in limits.values()):
                raise ValueError(f"Invalid rolling-summary limits in {path}")
            if (limits["summary_max_tokens"] + limits["trigger_delta_tokens"] + 1024
                    > limits["tail_budget_tokens"] or
                    limits["tail_budget_tokens"] >= limits["request_cap_tokens"]):
                raise ValueError(f"Inconsistent rolling-summary limits in {path}")
        if revised != original:
            metadata = path.stat()
            changes.append((path, original, revised, stat.S_IMODE(metadata.st_mode),
                            metadata.st_uid, metadata.st_gid))

    # Validate all files before touching any. Keep an individual recovery copy
    # next to every changed file, with its original permissions.
    backups: list[tuple[Path, Path]] = []
    try:
        for path, original, _revised, mode, uid, gid in changes:
            backup = path.with_name(f"{path.name}.codex-scf.{uuid.uuid4().hex}.bak")
            atomic_new_file(backup, original, mode, uid, gid)
            backups.append((path, backup))
        applied = []
        try:
            for path, _original, revised, mode, uid, gid in changes:
                atomic_write(path, revised, mode, uid, gid)
                applied.append(path)
        except Exception:
            recovery_errors = []
            for path, original, _revised, mode, uid, gid in changes:
                if path in applied:
                    try:
                        atomic_write(path, original, mode, uid, gid)
                    except Exception as exc:
                        recovery_errors.append(f"{path}: {exc}")
            if recovery_errors:
                raise RuntimeError("Activation failed; rollback incomplete: " + "; ".join(recovery_errors))
            raise
    except Exception:
        # Backups intentionally remain available if a write or rollback fails.
        raise
    return backups


def atomic_new_file(path: Path, data: bytes, mode: int, uid: int, gid: int) -> None:
    if path.exists() or path.is_symlink():
        raise ValueError(f"Refusing to overwrite backup: {path}")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    with os.fdopen(descriptor, "wb") as stream:
        preserve_metadata(stream.fileno(), path, mode, uid, gid)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-config", required=True, type=Path)
    parser.add_argument("--cloud-profiles-dir", type=Path)
    args = parser.parse_args()
    try:
        changed = activate(args.base_config, args.cloud_profiles_dir)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"SCF rolling-summary activation failed: {exc}\n")
    for path, backup in changed:
        print(f"Updated {path}; backup: {backup}")
    if not changed:
        print("SCF rolling-summary configuration already active; no files changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
