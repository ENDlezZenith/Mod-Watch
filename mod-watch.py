import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from functools import cache
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

import yaml

MODRINTH = os.environ.get("MODRINTH_API", "https://api.modrinth.com/v2")
CURSEFORGE = os.environ.get("CURSEFORGE_API", "https://api.curseforge.com/v1")
GITHUB = os.environ.get("GITHUB_API_URL", "https://api.github.com")
CF_KEY = os.environ.get("CURSEFORGE_API_KEY", "")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "")
STATE = Path("mod-watch.json")

CF_LOADERS = {"forge": 1, "fabric": 4, "quilt": 5, "neoforge": 6}
PAGES = {"modrinth": "https://modrinth.com/mod/",
         "curseforge": "https://www.curseforge.com/minecraft/mc-mods/"}
DOMAINS = {"modrinth.com": "modrinth", "curseforge.com": "curseforge"}
ICONS = {"ready": "✅ ready", "waiting": "⏳ waiting", "untrackable": "❓ can't track"}


class NotFound(Exception):
    pass


def http(url, method="GET", body=None, headers=None):
    """JSON request. Retries 429/5xx/network errors, except for POST."""
    req = urllib.request.Request(
        url, json.dumps(body).encode() if body is not None else None, method=method,
        headers={"User-Agent": f"mod-watch/0.1 (https://github.com/{REPO or 'local'})",
                 "Content-Type": "application/json", **(headers or {})})
    delays = iter([] if method == "POST" else [2, 4, 8])
    while True:
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                if url.startswith(MODRINTH) and res.headers.get("X-Ratelimit-Remaining") == "0":
                    time.sleep(int(res.headers.get("X-Ratelimit-Reset", 60)) + 1)
                return json.load(res)
        except urllib.error.HTTPError as err:
            if err.code in (404, 410):
                raise NotFound(url) from err
            wait = next(delays, None)
            if wait is None or (err.code != 429 and err.code < 500):
                raise
            wait = int(err.headers.get("X-Ratelimit-Reset") or wait)
        except (urllib.error.URLError, TimeoutError):
            wait = next(delays, None)
            if wait is None:
                raise
        time.sleep(min(wait, 90))


def cf(path, **params):
    if not CF_KEY:
        raise ValueError("CURSEFORGE_API_KEY is required to use CurseForge; "
                         "add it as a repository Actions secret")
    url = f"{CURSEFORGE}{path}?{urlencode(params)}".rstrip("?")
    return http(url, headers={"x-api-key": CF_KEY, "Accept": "application/json"})["data"]


@cache
def latest_release(method):
    if method == "modrinth":
        dates = {v["version"]: v["date"] for v in http(f"{MODRINTH}/tag/game_version")
                 if v["version_type"] == "release"}
        newest = max(dates, key=dates.get, default=None)
    else:
        found = [v["versionString"] for v in cf("/minecraft/version")
                 if re.fullmatch(r"\d+(\.\d+)*", v["versionString"])]
        newest = max(found, key=lambda s: tuple(map(int, s.split("."))), default=None)
    if not newest:
        raise ValueError(f"{method} returned no release Minecraft versions")
    return newest


@cache
def modrinth(slug, loader, mc):
    query = urlencode({"loaders": json.dumps([loader]), "game_versions": json.dumps([mc]),
                       "include_changelog": "false"})
    try:
        files = http(f"{MODRINTH}/project/{quote(slug)}/version?{query}")
    except NotFound:
        return "untrackable", ""
    if not files:
        return "waiting", ""
    return "ready", max(files, key=lambda f: f["date_published"])["version_number"]


@cache
def cf_project(slug):
    hits = cf("/mods/search", gameId=432, classId=6, searchFilter=slug, pageSize=50)
    return next((m for m in hits if m.get("slug", "").lower() == slug), None)


@cache
def curseforge(slug, loader, mc):
    project = cf_project(slug)
    if not project:
        return "untrackable", ""
    if loader not in CF_LOADERS:
        raise ValueError(f"CurseForge does not support loader {loader!r}")
    files = cf(f"/mods/{project['id']}/files", gameVersion=mc,
               modLoaderType=CF_LOADERS[loader], pageSize=50)
    if not files:
        return "waiting", ""
    best = max(files, key=lambda f: f["fileDate"])
    return "ready", best.get("displayName") or best["fileName"]


CHECKERS = {"modrinth": modrinth, "curseforge": curseforge}


def parse_entry(entry):
    """'sodium', 'modrinth:sodium' or a project URL -> (source or None, slug)."""
    value, source = str(entry).strip(), None
    prefix, _, rest = value.partition(":")
    if prefix.lower() in PAGES:
        source, value = prefix.lower(), rest
    url = urlsplit(value)
    site = DOMAINS.get(".".join((url.hostname or "").split(".")[-2:]))
    if site:
        source = site
        parts = [unquote(p) for p in url.path.split("/") if p]
        after = [parts[i + 1] for i, p in enumerate(parts[:-1]) if p in ("mod", "plugin", "mc-mods")]
        value = (after or parts[-1:] or [""])[0]
    slug = value.strip().rstrip("/").split("/")[-1].lower()
    if not slug:
        raise ValueError(f"invalid mod entry: {entry!r}")
    return source, slug


def load(path):
    cfg = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    if not isinstance(cfg, dict):
        raise ValueError("file is empty or not a settings list")
    for key in ("loader", "target", "preferred_method"):
        if not isinstance(cfg.get(key), str) or not cfg[key].strip():
            raise ValueError(f"{key!r} is required")
    if cfg["preferred_method"] not in PAGES:
        raise ValueError("preferred_method must be modrinth or curseforge")
    entries = cfg.get("mods") or []
    if not isinstance(entries, list):
        raise ValueError("'mods' must be a list")
    mods = {}
    for entry in entries:
        source, slug = parse_entry(entry)
        mods.setdefault(f"{source}:{slug}" if source else slug, (source, slug))
    if not mods:
        raise ValueError("no mods listed")
    return cfg["loader"].strip().lower(), cfg["target"].strip(), cfg["preferred_method"], mods


def check(mod, method, loader, mc):
    """Check one mod; an unprefixed mod tries the preferred source, then the other."""
    source, slug = mod
    order = [source] if source else [method] + [s for s in PAGES if s != method]
    results = []
    for i, src in enumerate(order):
        if src == "curseforge" and not CF_KEY and i:
            continue
        status, version = CHECKERS[src](slug, loader, mc)
        result = {"status": status, "version": version.replace("`", ""), "source": src, "slug": slug}
        if status == "ready":
            return result
        results.append(result)
    return next((r for r in results if r["status"] == "waiting"), results[0])


def link(r):
    return f"[{r['slug']}]({PAGES[r['source']]}{quote(r['slug'])})"


def summary(results):
    ready = sum(r["status"] == "ready" for r in results.values())
    if ready == len(results):
        return f"all {ready} required mods are ready"
    return f"{ready}/{len(results)} required mods ready"


def report(mc, loader, results):
    rows = [f"| {link(r)} | {ICONS[r['status']]} | {'`' + r['version'] + '`' if r['version'] else ''} |"
            for r in results.values()]
    lines = [f"**Minecraft {mc}** · {loader}", "", f"**{summary(results)}**", "",
             "| Mod | Status | Version |", "|---|---|---|", *rows]
    if any(r["status"] == "untrackable" for r in results.values()):
        lines += ["", "*can't track: no project was found. Check the project name.*"]
    return "\n".join(lines)


def news(results, old):
    """Lines worth notifying about. Empty means stay quiet."""
    def pick(status, new_only=True):
        return ", ".join(link(r) for k, r in results.items() if r["status"] == status
                         and not (new_only and old.get(k, {}).get("status") == status))
    lines = [f"{label}: {names}" for label, names in
             (("🆕 Now ready", pick("ready")), ("❓ Can't track", pick("untrackable"))) if names]
    if lines and (waiting := pick("waiting", new_only=False)):
        lines.append(f"⏳ Still waiting: {waiting}")
    return lines


def gh(method, path, body):
    return http(f"{GITHUB}/repos/{REPO}{path}", method, body,
                {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"})


def notify(name, mc, results, body, lines, issue):
    """Keep one issue per list and game version; comment only when there is news."""
    title = f"{name}: Minecraft {mc} - {summary(results)}"
    if issue:
        try:
            gh("PATCH", f"/issues/{issue}", {"title": title, "body": body})
            if lines:
                gh("POST", f"/issues/{issue}/comments",
                   {"body": "\n\n".join([f"**{summary(results)}**", *lines])})
            return issue
        except NotFound:
            pass
    return gh("POST", "/issues", {"title": title, "body": body})["number"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    live = bool(TOKEN and REPO)
    paths = sorted(p for p in Path().iterdir() if p.suffix in (".yml", ".yaml"))
    if not paths:
        sys.exit("No .yml or .yaml files found")

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    failed = False
    for path in paths:
        try:
            loader, target, method, mods = load(path)
            mc = latest_release(method) if target == "latest" else target
            key = [mc, [loader]]
            old = state.get(path.name, {})
            if old.get("key") != key:
                old = {}

            results = {k: check(m, method, loader, mc) for k, m in mods.items()}
            print(f"{path.stem}: {mc} - {summary(results)}")
            body = report(mc, loader, results)
            if not live:
                print(f"\n{body}\n")
                continue

            record = {"key": key, "mods": results, "issue": old.get("issue")}
            if record == old:
                continue
            record["issue"] = notify(path.stem, mc, results, body,
                                     news(results, old.get("mods", {})), old.get("issue"))
            state[path.name] = record
            STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
        except Exception as err:
            print(f"::error file={path}::{type(err).__name__}: {err}")
            failed = True
    sys.exit(int(failed))


if __name__ == "__main__":
    main()
