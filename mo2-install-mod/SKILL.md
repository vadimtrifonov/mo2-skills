---
name: mo2-install-mod
description: Install or replace game mods in MO2.
compatibility: MO2 2.5.2, MO2 2.5.3.
---

# Install Mods in MO2

## Instance paths

In `ModOrganizer.ini` → `[Settings]`, `base_directory` defaults to the INI's directory.
Use this resolved path as `$base` and as `%BASE_DIR%` in `download_directory` (default `%BASE_DIR%/downloads`).

## Archives

Use a ZIP, 7z, or RAR with a Data, game-root (Root Builder), or XML FOMOD layout.
Put metadata in `[General]` of an adjacent UTF-8 file named `<archive>.meta` (e.g. `Mod.zip.meta`).
The installer ignores `meta.ini` at the archive root and rejects FOMOD instructions that could overwrite the installed mod's `meta.ini`.

| Source | Archive location | Sidecar fields |
| --- | --- | --- |
| Local package (`--local`) | Outside the Downloads tree | `version`, optional `gameName` (defaults to the managed game) |
| Direct download | Directly in Downloads | `directURL`, `gameName`, `version` |
| Nexus download | Directly in Downloads | [Nexus metadata](#nexus-metadata) |

`installationFile` holds the download filename and stays empty for local packages.
MO2 caches download metadata.
Close MO2 when idle, then edit download sidecars without changing the `installed` and `uninstalled` flags.

For local packages and direct downloads, `gameName` must match the managed game or an alternative MO2 accepts (e.g. `SkyrimSE` for `SkyrimVR`).
For direct downloads, use the HTTP(S) archive URL.
Take `version` from the selected release's tag or notes and omit Nexus fields.

### Nexus metadata

Use the selected upload's `name`, `version`, and `fileCategory` in [MO2's download metadata](https://github.com/ModOrganizer2/modorganizer/blob/v2.5.2/src/downloadmanager.cpp).
`gameName` identifies the Nexus catalog (`SkyrimSE` even for VR uploads on `skyrimspecialedition`).

```ini
[General]
gameName=SkyrimSE
modID=62089
fileID=800142
repository=Nexus
name=Part 2 Engine Fixes VR v1.26
version=v1.26a
fileCategory=1
modName=Engine Fixes VR
category=108
installed=false
uninstalled=false
```

`category` is the mod's Nexus category ID.
`fileCategory`: MAIN 1, UPDATE 2, OPTIONAL 3, OLD_VERSION 4, MISCELLANEOUS 5, DELETED 6, ARCHIVED 7.

Optional `description` supplies the Downloads tooltip: HTML-escape the selected upload's plain text, replace line breaks with `<br />` followed by a newline, then apply Qt INI string encoding.

### INI encoding

Preserve key capitalization and leave `gameName`, `modID`, and `fileID` unquoted.
In [Qt INI](https://doc.qt.io/archives/qt-6.7/qsettings.html#Format-enum) strings, use `\\` for a literal backslash and `\"` for an embedded quote.
Enclose values containing commas or semicolons, or leading/trailing whitespace, in double quotes.
Escape a literal initial `@` as `@@`, and line breaks and tabs as `\n`, `\r`, and `\t`.

## Install or replace

Start MO2 if needed, then check the installer status from the skill directory:

```powershell
$client = 'plugins/mo2_install_mod/client.py'
mise exec -- python -B $client --instance $base status
```

`ready` confirms a matching plugin version.
Check `profile`, `downloads`, and `active` before installing.
For connection or version errors, see [setup](references/setup.md).

```powershell
mise exec -- python -B $client --instance $base install $archive --profile $profile --name $name
```

`--profile` checks the active profile without switching it.
`--name` creates a disabled mod.
To replace a mod, use `--replace` instead of `--name` with its exact installed name.
Replacement overwrites local edits across all profiles and honors MO2's backup setting.
It preserves notes, categories, and the active profile's priority and enabled state.

MO2 normalizes versions (`1.0.0` → `1.0.0.0`) and marks downloads installed.
Root Builder puts game-root files under `<mods>/<name>/Root/` and Data contents alongside `Root/`.

## Results and recovery

| Exit | JSON status |
| --- | --- |
| 0 | `ready` or `complete` (installed metadata verified after reload) |
| 1 | `failed` or `cancelled`; no automatic rollback |
| 2 | `needs_input`: handle `fomod-plus` below; leave other dialogs to the user |
| 3 | Still running or outcome unknown |

`install` and `respond` wait up to 120 seconds by default (`--wait 0` skips waiting after acknowledgment).
A timeout, Ctrl+C, or connection failure does not cancel installation.
Query the original `session` and `operation` instead of repeating `install`:

```powershell
mise exec -- python -B $client --instance $base --session $session status $operation
```

Replace `status` with `cancel` to request cancellation.
`cancel_requested` acknowledges the request; `cancelled` confirms cancellation.

## FOMOD Plus

For `dialog.kind="fomod-plus"`, use the current `dialog.view`, group IDs, and available `actions`.
`dialog.groups` shows counts, not option names.
Use `--group` to see each option's ID, name, selection state, and availability, or `--option` for its description.

```powershell
mise exec -- python -B $client --instance $base --session $session status $operation --group '0.1'
mise exec -- python -B $client --instance $base --session $session status $operation --option '0.1.0'
mise exec -- python -B $client --instance $base --session $session respond $operation --view $view --select '0.1.0' --action next
```

Repeat `--select` or `--deselect` for multiple changes.
Unspecified choices persist.
For radio groups, select a different option instead of deselecting.
`--action` defaults to `stay`; the wizard can offer `back`, `next`, or `install`.

Use the returned view after each answer.
`STALE_VIEW` can reflect changes on earlier pages.
`CHOICE_REJECTED` can leave partial selections without advancing.
A failed answer does not end the installation; query its status before responding again.

Report FOMOD choices in the final reply as in this example:

**FOMOD — powerofthree's Tweaks**

Main → DLL (select one)

- ☐ SSE/AE 1.7.99+ (default)
- ☐ SSE/AE 1.6.1170
- ☑ SSE 1.5.97
