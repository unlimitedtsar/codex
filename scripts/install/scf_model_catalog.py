#!/usr/bin/env python3
"""Seed a reviewed SCF model catalog and explicitly update its base prompt.

This never imports a distro's existing catalog into a shared root and never
overwrites a shared catalog during ordinary bootstrap.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import shutil
import stat
import tempfile


ASSETS = pathlib.Path(__file__).with_name("assets")
TEMPLATE = ASSETS / "ministral-catalog-template.json"
PROMPT = ASSETS / "ministral-3-8b-reasoning-base-instructions.md"
MODEL_SLUG = "Ministral-3-8B-Reasoning-2512-Q5_K_M.gguf"


def _read_inputs(template_path: pathlib.Path, prompt_path: pathlib.Path) -> tuple[dict, str]:
    for path in (template_path, prompt_path):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing or symlinked reviewed asset: {path}")
    catalog = json.loads(template_path.read_text(encoding="utf-8"))
    models = catalog.get("models") if isinstance(catalog, dict) else None
    if (not isinstance(models, list) or len(models) != 1
            or not isinstance(models[0], dict) or models[0].get("slug") != MODEL_SLUG
            or "base_instructions" in models[0]):
        raise ValueError("reviewed catalog template must have one matching model and no base prompt")
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    if not prompt:
        raise ValueError("reviewed base instructions are empty")
    return catalog, prompt


def _check_catalog_path(catalog_path: pathlib.Path, *, create_parent: bool) -> None:
    parent = catalog_path.parent
    root = parent.parent
    if root.is_symlink() or not root.is_dir():
        raise ValueError("shared root must be an existing real directory")
    if parent.is_symlink() or catalog_path.is_symlink():
        raise ValueError("refusing symlinked catalog or config directory")
    if create_parent:
        parent.mkdir(exist_ok=True)
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("catalog config directory must be a real directory")
    if catalog_path.exists() and not stat.S_ISREG(catalog_path.stat().st_mode):
        raise ValueError("catalog must be a regular file")


def _serialized(catalog: dict) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"


def _write_temp(path: pathlib.Path, contents: str, mode: int = 0o644) -> pathlib.Path:
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = pathlib.Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
        # New reviewed catalogs are shareable; replacements keep the target's
        # existing mode, which may protect customized catalog content.
        temp.chmod(mode)
        return temp
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def seed_if_missing(catalog_path: pathlib.Path, slug: str | None = None,
                    context_window: int | None = None,
                    *, template_path: pathlib.Path = TEMPLATE,
                    prompt_path: pathlib.Path = PROMPT) -> bool:
    """Create reviewed shared catalog only for the expected local model.

    Return False when a catalog already exists or a different model was selected.
    A file with pre-existing content is never read, copied, or overwritten here.
    """
    catalog_path = pathlib.Path(catalog_path)
    if slug is not None and slug != MODEL_SLUG:
        return False
    if context_window is not None and (type(context_window) is not int or context_window <= 0):
        raise ValueError("context_window must be a positive integer")
    _check_catalog_path(catalog_path, create_parent=True)
    if catalog_path.exists():
        return False
    catalog, prompt = _read_inputs(pathlib.Path(template_path), pathlib.Path(prompt_path))
    entry = catalog["models"][0]
    entry["base_instructions"] = prompt
    if context_window is not None:
        entry["context_window"] = context_window
        entry["max_context_window"] = context_window
        entry["auto_compact_token_limit"] = context_window * 84 // 100
    temp = _write_temp(catalog_path, _serialized(catalog))
    try:
        # Hard-link publication is atomic and refuses to replace an existing
        # target, including one created by a concurrent distro setup.
        try:
            os.link(temp, catalog_path)
        except FileExistsError:
            return False
        return True
    finally:
        temp.unlink(missing_ok=True)


def sync_base(catalog_path: pathlib.Path, slug: str | None = None,
              *, template_path: pathlib.Path = TEMPLATE,
              prompt_path: pathlib.Path = PROMPT) -> bool:
    """Explicitly replace only the matched model's base prompt, with backup."""
    catalog_path = pathlib.Path(catalog_path)
    _check_catalog_path(catalog_path, create_parent=False)
    if not catalog_path.is_file():
        raise ValueError(f"shared catalog does not exist: {catalog_path}")
    _, prompt = _read_inputs(pathlib.Path(template_path), pathlib.Path(prompt_path))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    models = catalog.get("models") if isinstance(catalog, dict) else None
    if not isinstance(models, list):
        raise ValueError("shared catalog has no models list")
    chosen_slug = slug or MODEL_SLUG
    matches = [model for model in models if isinstance(model, dict) and model.get("slug") == chosen_slug]
    if chosen_slug != MODEL_SLUG or len(matches) != 1:
        raise ValueError("shared catalog has no unique matching reviewed model")
    entry = matches[0]
    if entry.get("base_instructions") == prompt:
        return False
    entry["base_instructions"] = prompt
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = catalog_path.with_name(f"{catalog_path.name}.codex-scf.{stamp}.{os.getpid()}.bak")
    if backup.exists() or backup.is_symlink():
        raise ValueError("catalog backup target already exists")
    shutil.copy2(catalog_path, backup)
    temp = _write_temp(catalog_path, _serialized(catalog),
                       stat.S_IMODE(catalog_path.stat().st_mode))
    try:
        os.replace(temp, catalog_path)
    finally:
        temp.unlink(missing_ok=True)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared-root", required=True, type=pathlib.Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--seed", action="store_true", help="create reviewed catalog only if absent")
    action.add_argument("--sync-base", action="store_true", help="explicitly update only the base prompt")
    parser.add_argument("--model", default=MODEL_SLUG, help="expected local model slug")
    parser.add_argument("--context-window", type=int, help="local llama.cpp context window (seed only)")
    args = parser.parse_args()
    path = args.shared_root / "config" / "model_catalog.json"
    if args.seed:
        changed = seed_if_missing(path, args.model, args.context_window)
    else:
        if args.context_window is not None:
            parser.error("--context-window applies only to --seed")
        changed = sync_base(path, args.model)
    print("SCF model catalog updated." if changed else "SCF model catalog unchanged.")


if __name__ == "__main__":
    main()
