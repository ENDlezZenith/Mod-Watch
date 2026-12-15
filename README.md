# Mod-Watch

Tells you when your Minecraft mod lists are ready for a new version. It checks Modrinth and optionally CurseForge (since CurseForge checks require your own API key) periodically with GitHub Actions, then reports through GitHub Issues.

## Setup

1. Create your own copy: **Use this template**.
2. Edit the example `client.yml` or `server.yml` in the repository root, or add more `.yml` or `.yaml` files there.
3. Open **Actions → Mod watch → Run workflow**.
4. Check the **Issues** tab. There is one issue per list and Minecraft version.

Set `preferred_method` in every list to either `modrinth` or `curseforge`. This
selects the source used to resolve `target: latest` and the first source checked
for each mod; the other source is tried if a project or compatible file is not
found (CurseForge is skipped as a fallback when no API key is set). Using
`preferred_method: curseforge` requires a
`CURSEFORGE_API_KEY` repository secret under Settings → Secrets and variables →
Actions → Secrets. Generate a key in [CurseForge for Studios console](https://console.curseforge.com/).

For a one-off source choice, prefix an entry in `mods` with `curseforge:` or
`modrinth:`. An explicit prefix checks
only that source. CurseForge project URLs also work.

## What you'll receive

- A new issue when a list is first checked, and when the target version changes.
- A comment when more mods become ready, or a mod name can't be found.
