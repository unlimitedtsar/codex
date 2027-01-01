# Portable Codex-SCF in WSL

One complete Linux package lives on a Windows drive shared by the selected WSL
distros. One distro or several use the same release selector:

```text
<shared-root>/
  bin/codex-scf -> ../pkg/bin/codex
  pkg -> releases/<SCF-version>
  releases/<SCF-version>/         immutable complete packages
  config/
    managed-distros.json         enrolled distro names
    profiles/*.config.toml        shared cloud model/provider settings
    provider-defaults.json       bootstrap seed for new profiles
    model_catalog.json           shared local-model metadata and base prompt
```

Each distro keeps its own `~/.codex` sessions, daemon and credentials. Its
root-owned `/etc/codex-scf/shared-root` records the path as *that distro* sees
it, and `/usr/local/bin/codex-scf` launches the selected shared binary. Never
put API keys under `<shared-root>` or in this repository. The installer does
not pull from upstream or replace an official `codex` command.

## Reviewed local-model base instructions

The reviewed Ministral base prompt lives in
`assets/ministral-3-8b-reasoning-base-instructions.md`, with nonsecret model
metadata in `assets/ministral-catalog-template.json`. When configuring that
exact local model on a new shared root, setup seeds `config/model_catalog.json`
once and points each distro at it. Setup never copies an existing distro catalog
or overwrites an existing shared catalog.

After reviewing a later prompt change, update an already installed shared
catalog explicitly, once for all distros:

```bash
python3 scripts/install/scf_model_catalog.py \
  --shared-root /mnt/d/wsl/codex-scf --sync-base
```

This changes only the matching model's `base_instructions` and backs up the
previous catalog beside it. Keep custom catalog changes under review; ordinary
setup preserves them. After active tasks finish, restart the managed daemon in
each enrolled distro with `codex-scf app-server daemon restart`, then start a
new Codex-SCF session so it loads the new instructions.

## Shared agent profiles

Place a nonsecret persona under `<shared-root>/profiles/<name>/` with a
`profile.toml` containing `name = "<name>"` and
`instructions_file = "developer_instructions.md"`, plus that Markdown file.
The distro setup registers it as `~/.codex/<name>.config.toml` without changing
the default agent or model/provider unless a shared default-agent selector is
set. Select it with `codex-scf --profile <name>`
(or `codex-scf exec --profile <name> "task"`). The generated profile includes
the SCF local-model tool rules, then the persona text. Re-run the distro setup
after editing the Markdown to refresh the generated profile. Copy the persona
directory to the new machine's shared root before setup to make it available
there. Do not run an ad hoc persona `load.sh` that rewrites the default
`~/.codex/config.toml`; the setup registers profiles by name instead.

To make an agent the default in every enrolled distro, run this once per distro
after registration (using that distro's path to the shared root and fork clone):

```bash
python3 scripts/install/configure-scf-runtime.py \
  --shared-root /mnt/d/wsl/codex-scf --set-default-agent dan
```

This stores the nonsecret selection in `config/default-agent-profile.json` and
marks the managed `developer_instructions` in each distro's base config. Future
distro setup reads the shared selector and restores the default without changing
the model or provider. The command backs up an existing config before replacing
its instructions. If a distro has different, unmarked custom instructions,
ordinary setup preserves them; explicitly use `--set-default-agent` there to
replace them. Re-run setup after changing the persona Markdown to refresh it.

## Cloud model profiles and local keys

Each shared `config/profiles/{gpt,gemini,deepseek}.config.toml` owns its model,
provider endpoint and `env_key` name. For example, edit the shared Gemini file
in one place (the installed profile is linked into each WSL distro):

```toml
model_provider = "gemini_api"
model = "REPLACE_WITH_GEMINI_MODEL"

[model_providers.gemini_api]
name = "Gemini Responses Gateway"
base_url = "https://gemini-gateway.example.invalid/v1"
wire_api = "responses"
env_key = "GEMINI_API_KEY"
requires_openai_auth = false
supports_websockets = false
```

Replace the model and endpoint with those supplied by a **Responses-compatible**
gateway; the example URL cannot be used as-is. `env_key` names a variable, not
its secret value. Put `GEMINI_API_KEY='...'` in each distro's protected
`~/.config/codex-scf/local.env`, then restart its daemon if running. Select
the shared profile with `codex-scf --profile gemini`; the base Dan instructions
are inherited. The base `~/.codex/config.toml` normally keeps only the local
provider. When a cloud provider is explicitly installed as the **bare CLI
default**, setup mirrors its provider table into base config because this fork
has no default-profile pointer; use `--profile` for the one-file cloud setup.
`provider-defaults.json` is only a seed for new or incomplete profile files,
not the place to edit an existing cloud endpoint.

## Requirements and building the package

- Windows with WSL, at least one explicitly chosen distro with a non-root
  default user, `wslpath`, Bash, Python 3.11+ (or Python 3.10 plus `tomli`),
  `flock` and `realpath`.
- Put this fork's clone on a Windows drive accessible from *every* selected
  distro. Choose a shared directory on a drive they can all mount; it need not
  be `D:` or `/mnt/d`. The bootstrap maps each Windows path with that distro's
  `wslpath` and checks the round trip.
- For a source build, install this fork's Rust/Cargo and native build
  prerequisites described in [the package builder](../codex_package/README.md).
  Stage the package outside the shared directory. The package target must
  match WSL's `uname -m`: `x86_64-unknown-linux-gnu` or
  `aarch64-unknown-linux-gnu`.

For example, in the *first* chosen WSL distro, from the cloned fork:

```bash
cd /mnt/e/src/codex                         # replace with your clone path
python3 scripts/build_codex_package.py \
  --target x86_64-unknown-linux-gnu \
  --package-version 0.0.0-scf.1 \
  --package-dir "$HOME/scf-build/package"
```

Use a new `0.0.0-scf.<version>` for every changed package; an existing release
cannot be overwritten with different bytes. The model server and any cloud
credentials are separate prerequisites, not part of the binary package.

## First installation: one or many distros

In Windows PowerShell, run `powershell.exe -NoProfile -ExecutionPolicy Bypass`
to open a process-scoped shell, then run from the fork's clone:

```powershell
$distros = @('Ubuntu')                    # or @('Ubuntu', 'Debian', 'Other')
$shared = 'E:\tools\codex-scf'            # any non-root Windows drive directory
& .\scripts\install\bootstrap-scf-shared.ps1 `
  -Distros $distros -SharedWindowsRoot $shared `
  -PackageDir '/home/me/scf-build/package' `
  -Provider local4321 -Model '<actual-model-id>'
```

`-PackageDir` is an absolute Linux path visible in the **first** listed
distro. Replace the model ID with the actual local server model ID (the
`local4321` provider defaults to `http://127.0.0.1:4321/v1`), or choose a
configured `gpt_api`, `gemini_api` or `deepseek_api` provider and its model.
Cloud templates are placeholders until their endpoint/key is configured.
The bootstrap validates the package, installs the launcher and root mapping in
each distro, merges runtime policy without replacing unrelated user settings,
provisions a persistent daemon, verifies binary parity, then enrolls the
distros. It refuses an existing different root or running mismatched daemon.
Add credentials only in **each distro's** `~/.config/codex-scf/local.env`;
protect that file with `chmod 600`. After adding or changing it, run
`codex-scf app-server daemon restart` in that distro so the daemon inherits
the new environment. Invoke this through the distro launcher
(`/usr/local/bin/codex-scf`), never through the shared binary or its symlink:
those paths bypass `local.env` and can start a daemon without the API key. Do
not paste keys into the shared config.

To add another distro later, use the same command with `-Distros @('NewDistro')`
and **omit** `-PackageDir`. It joins the existing package; no second binary is
installed. The bootstrap revalidates already-enrolled distros before updating
the registry. To adopt an older installation with no registry, use
`-EnrollExisting`, omit `-PackageDir` and list **all** distros already using
the shared package. Older launchers without `/etc/codex-scf/shared-root` cannot
be discovered reliably, so inspect them before legacy enrollment.

## Upgrade all enrolled distros together

Finish Codex work first. Stop each enrolled daemon when no task is active:

```powershell
foreach ($distro in $distros) {
  wsl.exe -d $distro -- codex-scf app-server daemon stop
}
& .\scripts\install\upgrade-scf-shared.ps1 `
  -SharedWindowsRoot $shared -PackageDir '/home/me/scf-build/package-next'
```

The upgrade command reads the enrolled list automatically. If you pass
`-Distros`, it must match the **entire** registry; a subset or extra distro is
rejected. It blocks new `codex-scf` launches during the transaction, waits
for an in-flight standalone installer, checks that both launcher and daemon
state are safe, atomically selects the release, updates all daemon copies and
verifies them. A failed daemon update selects the previous release and repairs
all daemons; incomplete rollback is reported explicitly. Old releases remain
for recovery. The daemon cannot expose a trustworthy active-task count, so
the precondition to finish work and stop daemons is mandatory.

Use the standalone `install-scf-shared-package.sh` only for deliberate
package-only maintenance; it does **not** synchronize daemon copies and refuses
to run during a coordinated upgrade. The old
`install-scf-local-package.sh` forwards to that shared installer, so it cannot
create a per-distro standalone copy.

An interrupted upgrade may leave `<shared-root>/.upgrade-in-progress`, which
intentionally blocks launches. Check that no upgrade process remains, inspect
the selected release and every enrolled daemon, then recover or remove that
exact gate only after confirming consistency. Do not blindly delete it.

## Current two-distro installation

The existing machine's defaults remain `D:\wsl\codex-scf` with
`Ubuntu-22.04` and `ubuntu`. Its package was already migrated to `releases/`.
One-time enrollment uses the bootstrap with both distro names,
`-EnrollExisting`, `-Provider local4321`, the actual configured model ID, and
no `-PackageDir`. Thereafter the same portable commands above apply.

Check each distro after setup or upgrade with `codex-scf --version`,
`codex-scf doctor --summary`, and a short real chat. The daemon and model
server are local per-distro concerns even though the CLI package is shared.
