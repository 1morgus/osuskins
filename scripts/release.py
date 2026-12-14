"""Build a complete snapshot and publish only a verified draft."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from organize_skins import HERE, analyze, folders
from generate_previews import cards, render, slug

REPO = HERE.parent
API = "repos/{owner}/{repo}"
BUILD = ["scripts/release.py", "scripts/organize_skins.py", "scripts/elements.json",
         ".gitattributes"]


def run(*args):
    return subprocess.check_output(args, cwd=REPO).decode("utf-8").rstrip("\n")


def api(endpoint, *args):
    return json.loads(run("gh", "api", API + endpoint, *args))


def previous():
    # Ignore drafts left by interrupted uploads. Never interpret API failure as first run.
    releases = json.loads(run("gh", "release", "list", "--exclude-drafts",
                              "--exclude-pre-releases", "--limit", "1", "--json", "tagName"))
    return api("/releases/latest")["tag_name"] if releases else None


def tree(ref):
    data = run("git", "ls-tree", "-z", ref + ":skins")
    result = {}
    for record in data.split("\0"):
        if record:
            info, name = record.split("\t", 1)
            if info.split()[1] == "tree":
                result[name] = info.split()[2]
    return result


def changes(old, new):
    common = old.keys() & new.keys()
    return {
        "Added": new.keys() - old.keys(),
        "Modified": {n for n in common if old[n] != new[n]},
        "Unchanged": {n for n in common if old[n] == new[n]},
        "Removed": old.keys() - new.keys(),
    }


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def checksum(path):
    with path.open("rb") as stream:
        return digest(stream)


def valid(path, members):
    if not members or not path.is_file() or not path.stat().st_size:
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            if sorted(archive.namelist()) != sorted(members):
                return False
            for name, source in members.items():
                info = archive.getinfo(name)
                if (info.file_size != source.stat().st_size
                        or info.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                        or info.external_attr >> 28 == 10):
                    return False
                with archive.open(info) as stream:
                    if digest(stream) != checksum(source):
                        return False
        return True
    except (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error, ValueError, OSError):
        return False


def pack(path, members):
    if (path.suffix != ".osk" or
            "skin.ini" not in members or any(n.casefold().startswith("extras/") for n in members)):
        raise ValueError(f"Incomplete input for {path.name}")
    if valid(path, members):
        print(f"Reused {path.name}")
        return False
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, source in sorted(members.items()):
            archive.write(source, name)
    if not valid(path, members):
        raise ValueError(f"Invalid archive: {path.name}")
    print(f"Built {path.name}")
    return True


def assets(release_id):
    pages = api(f"/releases/{release_id}/assets?per_page=100", "--paginate", "--slurp")
    return {entry["name"]: entry for page in pages for entry in page}


def download(asset, path):
    with path.open("xb") as stream:
        subprocess.run(["gh", "api", API + "/releases/assets/" + str(asset["id"]),
                        "-H", "Accept: application/octet-stream"], stdout=stream, check=True)


def label(name):
    return re.sub(r"([\\\x60*_[\]<>|~#!&])", r"\\\1", name)


def notes(tag, groups, links):
    url = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/releases/download/{tag}"
    lines = ["## Downloads", "", cards(url, links)]
    lines += ["", "## Changes", ""]
    for title, names in groups.items():
        lines.append(f"- **{title} ({len(names)})** " + (", ".join(map(label, sorted(names))) or "—"))
    return "\n".join(lines)


def publish(tag, head, body, paths):
    skins = {p for p in paths if p.suffix == ".osk"}
    expected = skins | {p.with_suffix(".png") for p in skins}
    if not skins or set(paths) != expected or len(paths) != len(expected):
        raise ValueError("Every skin requires one .osk and one .png preview")
    note_file = paths[0].parent / "notes.md"
    note_file.write_text(body, encoding="utf-8")
    run("gh", "release", "create", tag, "--draft", "--target", head,
        "--title", tag, "--notes-file", str(note_file))
    for start in range(0, len(paths), 20):
        run("gh", "release", "upload", tag, *map(str, paths[start:start + 20]))
    release_id = run("gh", "release", "view", tag, "--json", "databaseId", "--jq", ".databaseId")
    uploaded = assets(release_id)
    if set(uploaded) != {p.name for p in paths}:
        raise ValueError("Incomplete upload")
    for path in paths:
        entry = uploaded[path.name]
        if (entry["state"] != "uploaded" or entry["size"] != path.stat().st_size
                or entry.get("digest") != "sha256:" + checksum(path)):
            raise ValueError(f"Upload verification failed: {path.name}")
    run("gh", "release", "edit", tag, "--draft=false", "--latest")


def main():
    roots = folders()
    if not roots:
        print("No skins. Skipping publication.")
        return
    plans = [analyze(root, package=True, verbose=False) for root in roots]
    if any(plan.unknown for plan in plans):
        raise ValueError("Resolve unknown files in scripts/overrides.json before publishing")
    head = run("git", "rev-parse", "HEAD")
    new = tree(head)
    if set(new) != {root.name for root in roots}:
        raise ValueError("Skin folders differ from the checked-out commit")
    old, cache, changed = {}, {}, set()
    refresh = False
    last = previous()
    force = os.getenv("REBUILD") == "true"
    if last:
        ref = "refs/tags/" + last
        old = tree(ref)
        changed = set(run("git", "diff", "--no-renames", "--name-only", "-z",
                          ref, head, "--", "skins/", "scripts/", ".gitattributes").split("\0"))
        force = force or not changed.isdisjoint(BUILD)
        if not force:
            refresh = not changed.isdisjoint({"scripts/generate_previews.py", "scripts/requirements.txt"})
            release_id = run("gh", "release", "view", last, "--json", "databaseId", "--jq", ".databaseId")
            cache = assets(release_id)
            if (os.getenv("GITHUB_EVENT_NAME") == "push" and not refresh
                    and old == new and "scripts/overrides.json" not in changed
                    and all(slug(n) + ext in cache for n in new for ext in (".osk", ".png"))):
                print("Published skin sources are unchanged.")
                return
    groups = changes(old, new)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    tag = f"skins-{stamp}-{os.environ['GITHUB_RUN_NUMBER']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    with tempfile.TemporaryDirectory() as work:
        paths, links, rebuilt = [], {}, False
        for plan in plans:
            name = plan.root.name
            path = Path(work) / (slug(name) + ".osk")
            if path in paths:
                raise ValueError(f"Asset name collision: {path.name}")
            dirty = any(p.relative_to(REPO).as_posix() in changed for p in plan.main.values())
            if name in old and not dirty and path.name in cache:
                download(cache[path.name], path)
            if pack(path, plan.main):
                rebuilt = True
            elif name in groups["Modified"]:
                groups["Modified"].remove(name)
                groups["Unchanged"].add(name)
            paths.append(path)
            links[name] = path.name
            refresh |= path.with_suffix(".png").name not in cache
        if not rebuilt and not groups["Removed"] and not refresh:
            print("No changes to published skins.")
            return
        for plan in plans:
            preview = (Path(work) / links[plan.root.name]).with_suffix(".png")
            render(plan, preview)
            paths.append(preview)
        publish(tag, head, notes(tag, groups, links), paths)


if __name__ == "__main__":
    main()
