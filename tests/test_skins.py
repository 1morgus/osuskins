import contextlib
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import uuid
import unittest
from unittest.mock import patch
import zipfile
from PIL import Image

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "scripts"))
import organize_skins as org
import release as rel


def clean(func, path, exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


class SkinTests(unittest.TestCase):
    def setUp(self):
        self.repo = BASE / uuid.uuid4().hex
        self.repo.mkdir()
        self.addCleanup(shutil.rmtree, self.repo, onerror=clean)
        self.skin = self.repo / "skins" / "Łódź [雪] #1"
        self.put("skin.ini", "[General]\nName: Test\n")

    def put(self, name, data="data"):
        path = self.skin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
        return path

    def plan(self, **kw):
        return org.analyze(self.skin, verbose=False, **kw)

    def test_elements(self):
        self.put("skin.ini", """[General]
CustomComboBurstSounds: 1
[Fonts]
HitCirclePrefix: Digits\\circle
ScorePrefix: hud/Blue
ComboPrefix: Combo
[Mania]
Keys: 4
NoteImage0H: Keys\\first
KeyImage1D: down.png
[Mania]
Keys: 7
Hit300g: perfect
StageBottom: bar
""")
        names = ["hit300-0.png", "hit300-1.png", "hit300-2.png", "hit300-0@2x.png",
                 "followpoint-123456789@2x.png", "sliderb99.png", "pippidonidle4.png",
                 "fruit-catcher-idle-3.png", "mania-noteSH-10.png", "Keys/first-33@2x.png",
                 "down@2x.png", "perfect-22.png", "bar-0.png", "Digits/circle-9.png",
                 "hud/Blue-percent.png", "Combo-x.png", "default-2.png", "cursor@2x.png",
                 "taiko-drum-hitfinish.ogg", "normal-hitnormal.wav", "comboburst-109.mp3",
                 "key-press-4.wav", "applause-S.ogg", "MainHUDComponents.json"]
        for name in names:
            self.put(name)
        self.put("normal-hitnormal2.wav")
        plan = self.plan()
        self.assertEqual(set(plan.main), {"skin.ini", *names})
        self.assertEqual(list(plan.extras), ["normal-hitnormal2.wav"])
        self.assertEqual(org.Elements(self.skin / "skin.ini").classify("default-2.png"),
                         "supported (font prefix overridden)")

    def test_ambiguity_and_overrides(self):
        for name in ("other.png", "key-press-5.wav", "cursor-0.png"):
            self.put(name)
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(len(self.plan().unknown), 3)
        self.assertIn("WARNING", log.getvalue())
        plan = self.plan(overrides={self.skin.name: {"other.png": "main",
                         "key-press-5.wav": "extra", "cursor-0.png": "extra"}})
        self.assertFalse(plan.unknown)
        self.assertIn("other.png", plan.main)
        self.assertEqual(len(plan.moves), 2)

    def test_apply_and_virtual_extras(self):
        names = ["art/layers.psd", "preview.png", "cursor-alt.png", "image.xcf", "logo.svg"]
        for name in names + ["extras/misc.xyz", ".DS_Store", "Thumbs.db", "desktop.ini"]:
            self.put(name)
        before = self.plan(package=True)
        self.assertEqual(set(before.extras), set(names))
        self.assertEqual(list(before.main), ["skin.ini"])
        self.assertTrue((self.skin / names[0]).exists())
        org.apply(self.plan())
        self.assertEqual(self.plan().moves, [])
        self.assertFalse(self.plan().extras)
        self.assertFalse(self.plan(package=True).extras)
        for name in names:
            self.assertEqual((self.skin / "extras" / name).read_bytes(), b"data")

    def test_collision(self):
        source = self.put("sub/art.psd")
        dest = self.put("extras/sub/ART.psd", "original")
        with self.assertRaises(ValueError):
            self.plan()
        self.assertNotIn("sub/art.psd", self.plan(package=True).main)
        self.assertTrue(source.exists())
        self.assertEqual(dest.read_text(), "original")
        self.assertNotEqual(rel.slug("A B"), rel.slug("A+B"))
        self.assertRegex(rel.slug(self.skin.name), "^[a-zA-Z0-9-]+$")

    def test_invalid_input(self):
        self.put("skin.ini", "[Mania]\nNoteImage0: extras/arrow")
        with self.assertRaises(ValueError):
            self.plan()
        self.put("skin.ini", "")
        with self.assertRaises(ValueError):
            self.plan()
        (self.skin / "skin.ini").unlink()
        with self.assertRaises(ValueError):
            self.plan()
        with self.assertRaises(ValueError):
            rel.pack(self.repo / "empty.osk", {})

    def test_repair(self):
        self.put("cursor.png")
        path = self.repo / "demo.osk"
        members = self.plan().main
        self.assertTrue(rel.pack(path, members))
        self.assertFalse(rel.pack(path, members))
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.namelist(), ["cursor.png", "skin.ini"])
        path.write_bytes(b"bad")
        self.assertTrue(rel.pack(path, members))
        self.put("cursor.png", "diff")
        self.assertTrue(rel.pack(path, members))

    def test_unknown_stops_release(self):
        self.put("unlisted.png")
        with (patch.object(rel, "folders", return_value=[self.skin]),
              patch.object(rel, "publish") as publish,
              contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ValueError)):
            rel.main()
        publish.assert_not_called()

    def test_empty_collection(self):
        with patch.object(rel, "folders", return_value=[]), patch.object(rel, "publish") as publish:
            rel.main()
        publish.assert_not_called()

    def test_no_extras_archive(self):
        self.put("extras/info.txt")
        self.put("preview.png")
        main, extra = self.repo / "test.osk", self.repo / "test-extras.zip"
        plan = self.plan(package=True)
        rel.pack(main, plan.main)
        with zipfile.ZipFile(main) as archive:
            self.assertEqual(archive.namelist(), ["skin.ini"])
        with self.assertRaises(ValueError):
            rel.pack(extra, plan.extras)
        with patch.object(rel, "run") as run, self.assertRaises(ValueError):
            rel.publish("tag", "head", "notes", [main, extra])
        run.assert_not_called()

    def test_snapshots(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Tests", "-c", "user.email=t@example.org",
                            *args], cwd=self.repo, check=True, stdout=subprocess.PIPE)

        def commit():
            git("add", ".")
            git("commit", "-qm", "test")

        history, downloads = [], []

        def publish(tag, head, body, paths):
            git("tag", tag, head)
            history.append((tag, body, {p.name: p.read_bytes() for p in paths}))

        def fetch(data, path):
            downloads.append(path.suffix)
            path.write_bytes(data)

        git("init", "-q", "-b", "main")
        git("config", "core.autocrlf", "false")
        self.put("extras/info.txt")
        commit()
        real_run = rel.run
        env = {"GITHUB_REPOSITORY": "example/skins", "GITHUB_RUN_ATTEMPT": "1",
               "GITHUB_RUN_NUMBER": "1", "REBUILD": "false"}

        @contextlib.contextmanager
        def scratch():
            work = self.repo / "output"
            work.mkdir()
            try:
                yield work
            finally:
                shutil.rmtree(work)

        with (patch.dict(os.environ, env), patch.object(rel, "REPO", self.repo),
              patch.object(rel.tempfile, "TemporaryDirectory", scratch),
              patch.object(rel, "folders", lambda: org.folders(self.repo / "skins")),
              patch.object(rel, "previous", lambda: history[-1][0] if history else None),
              patch.object(rel, "publish", publish), patch.object(rel, "download", fetch),
              patch.object(rel, "assets", lambda _: history[-1][2]),
              patch.object(rel, "run", lambda *a: "42" if a[0] == "gh" else real_run(*a))):
            rel.main()
            stem = rel.slug(self.skin.name)
            self.assertEqual(set(history[0][2]), {stem + ".osk", stem + ".png"})
            with Image.open(io.BytesIO(history[0][2][stem + ".png"])) as image:
                self.assertEqual(image.size, (500, 200))
                image.verify()
            url = f"https://github.com/example/skins/releases/download/{history[0][0]}/{stem}"
            self.assertIn(f'<a href="{url}.osk"><img src="{url}.png"', history[0][1])
            self.assertNotIn("extras", history[0][1])
            self.put("extras/info.txt", "changed")
            commit()
            self.put("extras/file.png")
            commit()
            os.environ["GITHUB_RUN_NUMBER"] = "2"
            rel.main()
            self.assertEqual(downloads, [".osk"])
            self.assertEqual(len(history), 1)
            Image.new("RGB", (20, 20), "yellow").save(self.skin / "cursor.png")
            commit()
            os.environ["GITHUB_RUN_NUMBER"] = "5"
            rel.main()
            self.assertIn("Modified (1)", history[-1][1])
            rel.main()
            self.assertEqual(len(history), 2)
            del history[-1][2][rel.slug(self.skin.name) + ".osk"]
            os.environ["GITHUB_RUN_ATTEMPT"] = "2"
            rel.main()
            self.assertEqual(len(history[-1][2]), 2)
            self.skin.rename(self.skin.parent / "Renamed")
            commit()
            os.environ["GITHUB_RUN_NUMBER"] = "3"
            rel.main()
            self.assertIn("Added (1)", history[-1][1])
            self.assertIn("Removed (1)", history[-1][1])
            downloads.clear()
            os.environ.update(REBUILD="true", GITHUB_RUN_NUMBER="4")
            rel.main()
            self.assertFalse(downloads)
            self.assertEqual(len(history), 5)

    def test_gallery_pairs(self):
        for count in (1, 2, 3, 4):
            links = {f'<skin "{i}">': f"{i}.osk" for i in range(count)}
            body = rel.cards("https://example.org", links)
            self.assertNotIn("<skin", body)
            rows = body.split("<tr>")[1:]
            self.assertEqual(len(rows), (count + 1) // 2)
            self.assertEqual([row.count("<img ") for row in rows],
                             [2] * (count // 2) + [1] * (count % 2))
            self.assertEqual(body.count(".osk"), count)

    def test_legacy_digit_bearings_and_density(self):
        # Same artwork at SD and HD, with an intentional 5 px left and 5 px
        # lower offset. 20x40 source pixels should be 16x32 in the preview.
        for n, density, suffix in [(1, 1, ""), (2, 2, "@2x")]:
            tile = Image.new("RGBA", (178*density, 178*density))
            tile.paste("white", tuple(i*density for i in (74, 74, 94, 114)))
            tile.save(self.skin / f"default-{n}{suffix}.png")
        path = self.repo / "preview.png"
        rel.render(self.plan(), path)
        with Image.open(path) as image:
            for x, y in ((166, 142), (422, 53)):
                patch = image.crop((x-30, y-30, x+30, y+30)).convert("L")
                bounds = patch.point(lambda v: 255 if v > 128 else 0).getbbox()
                self.assertEqual(bounds, (18, 18, 34, 50))

    def test_legacy_scale_with_custom_font_and_overlay(self):
        self.put("skin.ini", "[Fonts]\nHitCirclePrefix: digits/num")
        self.put("digits/num-1.png")
        Image.new("RGB", (10, 20), "white").save(self.skin / "digits/num-1.png")
        Image.new("RGB", (150, 150), "red").save(self.skin / "hitcircle.png")
        Image.new("RGB", (4, 4), "blue").save(self.skin / "hitcircleoverlay@2x.png")
        path = self.repo / "preview.png"
        rel.render(self.plan(), path)
        with Image.open(path) as image:
            self.assertGreater(image.getpixel((166, 142))[2], 200)
            self.assertGreater(image.getpixel((166, 136))[1], 200)
            self.assertLess(image.getpixel((166, 132))[1], 20)
            self.assertGreater(image.getpixel((235, 142))[0], 200)

    def test_preview_uses_skin(self):
        self.put("skin.ini", "[General]\nName: Different\n[Colours]\nCombo1: 25,100,150")
        for name, colour in [("cursor@2x.png", "yellow"), ("hitcircle.png", "white")]:
            Image.new("RGB", (96, 96), colour).save(self.skin / name)
        path = self.repo / "preview.png"
        rel.render(self.plan(), path)
        with Image.open(path) as image:
            self.assertEqual(image.getpixel((110, 105)), (255, 255, 0))
            self.assertEqual(image.getpixel((140, 142)), (25, 100, 150))
            self.assertIsNotNone(image.crop((0, 0, 300, 45)).getbbox())

    def test_verified_draft(self):
        path = self.repo / "skin.osk"
        rel.pack(path, self.plan().main)
        preview = path.with_suffix(".png")
        rel.render(self.plan(), preview)
        uploaded = {p.name: {"state": "uploaded", "size": p.stat().st_size,
                            "digest": "sha256:" + rel.checksum(p)} for p in (path, preview)}
        with patch.object(rel, "run") as run, patch.object(rel, "assets", return_value=uploaded):
            rel.publish("tag", "head", "notes", [path, preview])
            run.assert_called_with("gh", "release", "edit", "tag", "--draft=false", "--latest")

    def test_bad_upload_stays_draft(self):
        path = self.repo / "skin.osk"
        rel.pack(path, self.plan().main)
        with patch.object(rel, "run") as run, patch.object(rel, "assets", return_value={}):
            with self.assertRaises(ValueError):
                rel.publish("tag", "head", "notes", [path, path.with_suffix(".png")])
        self.assertFalse(any("edit" in call.args for call in run.call_args_list))
