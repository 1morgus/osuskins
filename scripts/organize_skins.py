"""Classify osu! skin files. Changes require an explicit --apply."""
import argparse
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "skins"
RULES = json.loads((HERE / "elements.json").read_text(encoding="utf-8"))
SYSTEM = {".ds_store", "thumbs.db", "desktop.ini", ".gitkeep"}


def key(name):
    return unicodedata.normalize("NFC", name).casefold()


def matches(patterns, value):
    return any(re.fullmatch(p, value, re.I) for p in patterns)


def safe(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError(f"Links are not supported: {path}")
    if re.search(r'[\\:*?"<>|\x00-\x1f]', path.name) or path.name.endswith((" ", ".")):
        raise ValueError(f"Unsafe path: {path}")


def folders(root=ROOT):
    safe(root)
    result = []
    for path in sorted(root.iterdir()):
        safe(path)
        if path.is_dir():
            result.append(path)
        elif key(path.name) not in SYSTEM:
            raise ValueError(f"Expected a skin directory: {path}")
    return result


def files(root, skip_extras=False):
    for path in sorted(root.iterdir()):
        safe(path)
        if path.is_dir():
            if skip_extras and key(path.name) == "extras":
                if path.name != "extras":
                    raise ValueError(f"Use lowercase extras/: {path}")
                continue
            yield from files(path)
        elif not path.is_file() or path.suffix.lower() == ".osk":
            raise ValueError(f"Invalid source: {path}")
        elif key(path.name) not in SYSTEM:
            yield path


class Elements:
    def __init__(self, ini):
        raw = ini.read_bytes()
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        config = raw.decode(encoding)
        if not config.strip() or "\0" in config:
            raise ValueError(f"Empty or invalid {ini}")
        self.static = {key(n) for group in RULES["png"].values() for n in group}
        self.frames = set(map(key, RULES["dash_frames"]))
        self.direct = set(map(key, RULES["direct_frames"]))
        self.fonts = {key(k): v for k, v in RULES["fonts"].items()}
        self.custom = set()
        self.animated = set()
        self.slider_ball = any(key(p.name) in ("sliderb.png", "sliderb@2x.png")
                               for p in ini.parent.iterdir())
        self.combo = False
        self.preview_colour = (255, 255, 255)
        self.overlay_above = True
        self.cursor_centre = True
        section = ""
        for line in config.splitlines():
            line = line.split("//", 1)[0].strip()
            if line.startswith("["):
                section = key(line.strip("[] "))
                continue
            option, sep, value = line.partition(":")
            option = key(option.strip())
            value = key(value.strip().strip('"').replace("\\", "/")).removeprefix("./")
            if not sep or not value:
                continue
            if section == "general" and option == "cursorcentre":
                self.cursor_centre = value in ("1", "true")
            if section == "general" and option == "customcomboburstsounds":
                self.combo = value in ("1", "true")
            if section == "general" and option in ("hitcircleoverlayabovenumber", "hitcircleoverlayabovenumer"):
                self.overlay_above = value in ("1", "true")
            if section in ("colours", "colors") and option == "combo1":
                if re.fullmatch(r"[0-9]{1,3}(?:\s*,\s*[0-9]{1,3}){2}", value):
                    self.preview_colour = tuple(min(255, int(v)) for v in value.split(","))
            if section == "fonts" and option in self.fonts:
                self.check_reference(value)
                self.fonts[option] = value
            elif section == "mania":
                value = value.removesuffix(".png").removesuffix("@2x")
                if matches(RULES["mania_animated"], option):
                    self.check_reference(value)
                    self.animated.add(value)
                elif matches(RULES["mania_static"], option):
                    self.check_reference(value)
                    self.custom.add(value)

    @staticmethod
    def check_reference(value):
        if value.startswith(("extras/", "/")) or ".." in value.split("/"):
            raise ValueError(f"Skin reference outside packaged resources: {value!r}")

    def texture(self, stem):
        for option, prefix in self.fonts.items():
            glyphs = "[0-9]" if option == "hitcircleprefix" else "(?:[0-9]|x|dot|comma|percent|pp)"
            if re.fullmatch(re.escape(prefix) + "-" + glyphs, stem):
                return "configured font"
        base = re.sub("-[0-9]+$", "", stem)
        if stem in self.custom or base in self.animated or stem in self.animated:
            return "configured mania"
        if stem in self.static:
            if self.slider_ball and stem in ("sliderb-nd", "sliderb-spec"):
                return "supported (overridden by sliderb)"
            if re.fullmatch(r"(?:default|score)-.+", stem):
                return "supported (font prefix overridden)"
            return "supported"
        if base in self.frames or re.sub("[0-9]+$", "", stem) in self.direct:
            return "supported frame"
        return None

    def classify(self, name):
        if name == "skin.ini" or name in map(key, RULES["layouts"]):
            return "configuration"
        stem, _, ext = name.rpartition(".")
        if ext == "png":
            result = self.texture(stem.removesuffix("@2x"))
            if result:
                return result
        if ext == "jpg" and stem.removesuffix("@2x") in RULES["jpg"]:
            return "supported"
        if ext in ("wav", "ogg", "mp3"):
            sample = stem.removeprefix("gameplay/")
            if sample in RULES["sound"] or matches(RULES["sound_patterns"], sample):
                if sample == "comboburst" and self.combo:
                    return "supported (numbered bursts selected)"
                return "supported sound"
            # Custom bank suffixes belong to beatmaps, not user skins.
            bank = re.sub("[0-9]+$", "", sample)
            if bank in RULES["sound"] and bank.startswith(("normal-", "soft-", "drum-", "taiko-")):
                return "extra"
        if ext in RULES["source_extensions"] or matches(RULES["extra_patterns"], name):
            return "extra"
        return "unknown"


@dataclass
class Plan:
    root: Path
    main: dict = field(default_factory=dict)
    extras: dict = field(default_factory=dict)
    moves: list = field(default_factory=list)
    unknown: list = field(default_factory=list)


def reserve(index, name):
    parts = name.split("/")
    for i in range(1, len(parts) + 1):
        partial = "/".join(parts[:i])
        entry = (partial, i == len(parts))
        old = index.setdefault(key(partial), entry)
        if old != entry:
            raise ValueError(f"Path collision: {old[0]} and {name}")


def check_target(root, relative):
    current = root
    for part in relative.split("/"):
        if not current.exists():
            return
        if not current.is_dir():
            raise ValueError(f"Collision: {current}")
        for child in current.iterdir():
            if key(child.name) == key(part):
                safe(child)
                if child.name != part:
                    raise ValueError(f"Collision: {child} and {part}")
        current /= part
    if current.exists() or current.is_symlink():
        raise ValueError(f"Collision: {current}")


def analyze(root, overrides=None, package=False, verbose=True):
    safe(root)
    plan = Plan(root)
    ini = root / "skin.ini"
    safe(ini)
    if not ini.is_file() or "skin.ini" not in os.listdir(root):
        raise ValueError(f"Missing {ini}")
    elements = Elements(ini)
    if overrides is None:
        overrides = json.loads((HERE / "overrides.json").read_text(encoding="utf-8"))
    choices = overrides.get(root.name, {})
    if not isinstance(choices, dict) or set(choices.values()) - {"main", "extra"}:
        raise ValueError(f"Invalid overrides for {root.name}")
    extra = root / "extras"
    safe(extra)
    if extra.exists() and not extra.is_dir():
        raise ValueError(f"Expected a directory: {extra}")
    index = {}
    for path in files(root, skip_extras=True):
        name = path.relative_to(root).as_posix()
        reserve(index, name)
        reason = choices.get(name) or elements.classify(key(name))
        if name == "skin.ini" and reason == "extra":
            raise ValueError("skin.ini must remain in the skin")
        if reason == "extra":
            if not package:
                check_target(extra, name)
            plan.extras[name] = path
            plan.moves.append((path, extra / name))
        elif reason == "unknown":
            plan.unknown.append(name)
            warning = f"{root.name!r} / {name!r} needs a decision"
            print("WARNING:", warning, file=sys.stderr)
            if os.getenv("GITHUB_ACTIONS") == "true":
                print("::warning::" + warning.replace("%", "%25"))
        else:
            plan.main[name] = path
        if verbose and reason != "unknown":
            label = "move to extras/" if reason == "extra" else reason
            print(f"{label}: {root.name!r} / {name!r}")
    return plan


def apply(plan):
    for source, target in plan.moves:
        check_target(plan.root / "extras", source.relative_to(plan.root).as_posix())
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive destination creation. If linking fails the source stays intact.
        os.link(source, target)
        source.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skin", help="Exact folder name under skins/")
    mode = parser.add_mutually_exclusive_group()
    for flag in ("dry-run", "apply", "check"):
        mode.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    roots = [p for p in folders() if args.skin is None or p.name == args.skin]
    if args.skin is not None and not roots:
        parser.error("Unknown skin")
    plans = [analyze(root) for root in roots]
    for plan in plans:
        print(f"{plan.root.name!r}: {len(plan.main)} main, {len(plan.moves)} extra, "
              f"{len(plan.unknown)} unknown")
        if args.apply:
            apply(plan)
    return int(any(p.unknown or (args.check and p.moves) for p in plans))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
