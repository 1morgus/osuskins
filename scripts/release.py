"""Build a complete snapshot and publish only a verified draft."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import unicodedata
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from organize_skins import HERE, analyze, folders

REPO = HERE.parent
API = "repos/{owner}/{repo}"
BUILD = ["scripts/release.py", "scripts/organize_skins.py", "scripts/elements.json",
         ".github/workflows/release.yml", ".gitattributes"]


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


def slug(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = re.sub("[^A-Za-z0-9]+", "-", ascii_name).strip("-")[:80] or "skin"
    return base + "-" + hashlib.sha256(name.encode()).hexdigest()[:16]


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
    if not members or (path.suffix == ".osk" and (
            "skin.ini" not in members or any(n.casefold().startswith("extras/") for n in members))):
        raise ValueError(f"Incomplete input for {path.name}")
    if valid(path, members):
        print(f"Reused {path.name}")
        return False
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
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
    lines = ["## Downloads", ""]
    for name, files in sorted(links.items()):
        row = f"- [{label(name)}]({url}/{files[0]})"
        if len(files) > 1:
            row += f" · [extras]({url}/{files[1]})"
        lines.append(row)
    lines += ["", "## Changes", ""]
    for title, names in groups.items():
        lines.append(f"- **{title} ({len(names)})** " + (", ".join(map(label, sorted(names))) or "—"))
    return "\n".join(lines)


def publish(tag, head, body, paths):
    if not paths or not any(p.suffix == ".osk" for p in paths):
        raise ValueError("No skins to publish")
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
    last = previous()
    force = os.getenv("REBUILD") == "true"
    if last:
        ref = "refs/tags/" + last
        old = tree(ref)
        force = force or bool(run("git", "diff", "--name-only", ref, head, "--", *BUILD))
        if not force:
            changed = set(run("git", "diff", "--no-renames", "--name-only", "-z",
                              ref, head, "--", "skins/").split("\0"))
            release_id = run("gh", "release", "view", last, "--json", "databaseId", "--jq", ".databaseId")
            cache = assets(release_id)
            if run("git", "rev-parse", ref + "^{commit}") == head:
                print("Commit already published. Checking assets.")
    groups = changes(old, new)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    tag = f"skins-{stamp}-{os.environ['GITHUB_RUN_NUMBER']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    with tempfile.TemporaryDirectory() as work:
        paths, links, rebuilt = [], {}, False
        for plan in plans:
            name = plan.root.name
            links[name] = []
            for suffix, members in [(".osk", plan.main), ("-extras.zip", plan.extras)]:
                if not members:
                    continue
                path = Path(work) / (slug(name) + suffix)
                if path in paths:
                    raise ValueError(f"Asset name collision: {path.name}")
                dirty = any(p.relative_to(REPO).as_posix() in changed for p in members.values())
                if name in old and not dirty and path.name in cache:
                    download(cache[path.name], path)
                rebuilt |= pack(path, members)
                paths.append(path)
                links[name].append(path.name)
        if not rebuilt and last and run("git", "rev-parse", ref + "^{commit}") == head:
            print("Already published and verified.")
            return
        publish(tag, head, notes(tag, groups, links), paths)


if __name__ == "__main__":
    main()
