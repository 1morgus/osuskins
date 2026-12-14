"""Render 500x200 skin cards locally or as part of a release."""
import argparse
import hashlib
import html
import os
import re
import unicodedata

from PIL import Image, ImageChops, ImageDraw, ImageFont

from organize_skins import Elements, HERE, analyze, folders, key

SCALE = 4
SIZE = (500, 200)
REPO = HERE.parent


def slug(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = re.sub("[^A-Za-z0-9]+", "-", ascii_name).strip("-")[:80] or "skin"
    return base + "-" + hashlib.sha256(name.encode()).hexdigest()[:16]


def upright_font(size):
    for face in ("arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(face, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


# One logical SD pixel per preview pixel. See ppy/osu, Skinning/Legacy/
# OsuLegacySkinTransformer.cs (HitCircleText) and LegacyMainCirclePiece.cs.
NOTE_SCALE = 1.0
GLYPH_SCALE = 0.8
CURSOR_SCALE = 0.8


def render(plan, output):
    assets = {key(name): path for name, path in plan.main.items()}
    config = Elements(plan.main["skin.ini"])
    colour = config.preview_colour
    canvas = Image.new("RGBA", (500 * SCALE, 200 * SCALE), "black")
    draw = ImageDraw.Draw(canvas)

    def sprite(stem, scale, tint=None, limit=256):
        source = assets.get(stem + "@2x.png") or assets.get(stem + ".png")
        if not source:
            return None
        with Image.open(source, formats=["PNG"]) as im:
            if max(im.size) > 8192:
                raise ValueError(f"Oversized preview texture: {source}")
            density = 2 if source.stem.casefold().endswith("@2x") else 1
            # Keep the entire texture, including transparent bearings and shadows.
            factor = min(1 / density, limit / max(im.size)) * scale * SCALE
            size = tuple(max(1, round(d * factor)) for d in im.size)
            tile = im.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
        if tint:
            tile = ImageChops.multiply(tile, Image.new("RGBA", tile.size, (*tint, 255)))
        return tile

    def place(tile, x, y):
        if tile is not None:
            canvas.alpha_composite(tile, (round(x * SCALE - tile.width / 2),
                                          round(y * SCALE - tile.height / 2)))

    def ring(x, y, radius, stroke, fill):
        draw.ellipse(((x-radius)*SCALE, (y-radius)*SCALE, (x+radius)*SCALE, (y+radius)*SCALE),
                     outline=fill, width=stroke*SCALE)

    circle = sprite("hitcircle", NOTE_SCALE, colour)
    overlay = sprite("hitcircleoverlay", NOTE_SCALE)
    for n, x, y, diameter in [(2, 422, 53, 200), (1, 166, 142, 164)]:
        approach = sprite("approachcircle", NOTE_SCALE * diameter / 128, colour)
        if approach is None:
            ring(x, y, diameter // 2, 3, colour)
        place(approach, x, y)
        if circle is None:
            ring(x, y, 52, 4, "white")
        place(circle, x, y)
        if not config.overlay_above:
            place(overlay, x, y)
        digit = sprite(f"{config.fonts['hitcircleprefix']}-{n}", NOTE_SCALE * GLYPH_SCALE,
                       limit=256 / GLYPH_SCALE)
        if digit is None:
            font = upright_font(round(40*SCALE*NOTE_SCALE))
            left, top, right, bottom = font.getbbox(str(n))
            digit = Image.new("RGBA", (right-left, bottom-top))
            ImageDraw.Draw(digit).text((-left, -top), str(n), font=font, fill="white")
        place(digit, x, y)
        if config.overlay_above:
            place(overlay, x, y)

    trail = sprite("cursortrail", CURSOR_SCALE)
    if trail is not None:
        for i in range(5):
            t = i / 5
            dot = trail.copy()
            dot.putalpha(trail.getchannel("A").point(lambda a: a * (0.32 + t)))
            place(dot, 16 + 94*t, 53 + 68*t - 16*t*t)
    cursor = sprite("cursor", CURSOR_SCALE)
    if cursor is None:
        draw.ellipse((97*SCALE, 92*SCALE, 123*SCALE, 118*SCALE), fill="white")
    for layer in (cursor, sprite("cursormiddle", CURSOR_SCALE)):
        if layer is not None:
            if config.cursor_centre:
                place(layer, 110, 105)
            else:
                canvas.alpha_composite(layer, (110*SCALE, 105*SCALE))

    name, font = plan.root.name, upright_font(26*SCALE)
    left, top, right, bottom = font.getbbox(name)
    title = Image.new("RGBA", (right-left, bottom-top))
    ImageDraw.Draw(title).text((-left, -top), name, fill="white", font=font)
    title.thumbnail((294*SCALE, 30*SCALE), Image.Resampling.LANCZOS)
    canvas.alpha_composite(title, (16*SCALE, 12*SCALE))
    canvas.convert("RGB").resize(SIZE, Image.Resampling.LANCZOS).save(output, "PNG")


def cards(url, links):
    if not links:
        return ""
    items = sorted(links.items())
    rows = ["<table>"]
    for i in range(0, len(items), 2):
        rows.append("  <tr>")
        for name, filename in items[i:i+2]:
            asset = html.escape(f"{url}/{filename}")
            preview = asset.removesuffix(".osk") + ".png"
            rows.append(f'    <td width="50%"><a href="{asset}">'
                        f'<img src="{preview}" alt="{html.escape(name)}" width="500"></a></td>')
        if i+1 == len(items) and i:
            rows.append('    <td width="50%"></td>')
        rows.append("  </tr>")
    return "\n".join([*rows, "</table>"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skin", help="Render one exact folder name")
    parser.add_argument("--readme", action="store_true", help="Refresh the full README gallery")
    args = parser.parse_args()
    roots = folders()
    if args.skin and args.skin not in {p.name for p in roots}:
        parser.error("Unknown skin")
    out = REPO / "previews"
    out.mkdir(exist_ok=True)
    for root in roots:
        if not args.skin or args.skin == root.name:
            target = out / (slug(root.name) + ".png")
            render(analyze(root, package=True, verbose=False), target)
            print(target)
    if args.readme:
        readme = REPO / "README.md"
        text = readme.read_text(encoding="utf-8")
        start, end = "<!-- skins -->", "<!-- /skins -->"
        before, _, rest = text.partition(start)
        _, marker, after = rest.partition(end)
        if not marker:
            parser.error("Missing README gallery markers")
        repo = os.getenv("GITHUB_REPOSITORY", "1morgus/osuskins")
        gallery = cards(f"https://github.com/{repo}/releases/latest/download",
                        {root.name: slug(root.name) + ".osk" for root in roots})
        readme.write_text(before + start + "\n" + gallery + "\n" + end + after,
                          encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
