"""Engine tests on synthetic recordings and snapshots.

    python -m unittest discover tests
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from wing_extractor import core

SR = 48000


def make_recording(folder: Path, parts=(SR, SR, SR // 2 + 17), channels=32, seed=1,
                   silent=(), noise=()) -> np.ndarray:
    """X-LIVE-like recording: 24-bit multichannel WAV split into several files.
    `silent` channels are digital zero; `noise` channels carry only low noise with one spike."""
    folder.mkdir(parents=True)
    rng = np.random.default_rng(seed)
    chunks = []
    for k, n in enumerate(parts):
        data = rng.integers(-2**23, 2**23, size=(n, channels), dtype=np.int32) << 8
        for c in silent:
            data[:, c] = 0
        for c in noise:   # about -110 dBFS RMS, like an unconnected input with the preamp on
            data[:, c] = rng.integers(-30, 30, size=n, dtype=np.int32) << 8
            if k == 0:
                data[100, c] = 1290 << 8       # about -76 dBFS spike
        chunks.append(data)
        sf.write(folder / f"{k + 1:08d}.WAV", data, SR, subtype="PCM_24")
    (folder / "._00000001.WAV").write_bytes(b"macOS metadata")   # must be ignored
    return np.concatenate(chunks)


def make_snap(path: Path) -> None:
    """Minimal WING snapshot: card outputs routed to inputs, channels and mains."""
    def inp(name="", mode="M"):
        return {"mode": mode, "name": name}
    ins = {"A": {str(i): inp() for i in range(1, 49)}, "USB": {str(i): inp() for i in range(1, 49)}}
    ins["A"]["5"]["mode"] = ins["A"]["9"]["mode"] = "ST"
    ins["USB"]["1"]["mode"] = "ST"
    ins["A"]["12"]["name"] = "Spare mic"
    channels = {   # channel: (name, group, input)
        1: ("Kick", "A", 1), 2: ("Snare", "A", 2), 3: ("", "A", 3), 4: ("OH", "A", 5),
        5: ("Bass", "A", 8), 6: ("Keys", "A", 9), 7: ("Click", "USB", 3), 8: ("PB", "USB", 1),
        9: ("Lead Vox", "A", 11), 10: ("Lead Vox FX", "A", 11),
    }
    ch = {str(n): {"name": nm, "in": {"set": {"altsrc": False}, "conn": {"grp": g, "in": i}}}
          for n, (nm, g, i) in channels.items()}
    crd = {str(k): {"grp": "OFF", "in": 0} for k in range(1, 65)}
    routes = {1: ("A", 1), 2: ("A", 2), 3: ("A", 3), 4: ("A", 5), 5: ("A", 6), 6: ("USB", 3),
              7: ("A", 8), 8: ("A", 9), 9: ("A", 10), 10: ("USB", 1), 11: ("USB", 2),
              12: ("A", 11), 13: ("A", 12), 33: ("MAIN", 1), 34: ("MAIN", 2)}
    for k, (g, i) in routes.items():
        crd[str(k)] = {"grp": g, "in": i}
    data = {"type": "snapshot.10", "ae_data": {
        "io": {"in": ins, "out": {"CRD": crd}}, "ch": ch, "aux": {},
        "main": {"1": {"name": "Main"}, "2": {"name": "Rec"}}}}
    path.write_text(json.dumps(data), "utf-8")


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.xlive = self.root / "X_LIVE"
        self.audio = make_recording(self.xlive / "4A1B2C3D", silent=(4, 7, 8), noise=(2,))
        recs, errors = core.scan(self.xlive)
        self.assertEqual(errors, [])
        self.rec = recs[0]

    def tearDown(self):
        self.tmp.cleanup()

    def layout(self):
        layout = core.new_layout()
        for i, n in enumerate(["Kick", "Snare", "Unused", "Keys.L", "Silent", "Bass", "Gtr",
                               "Amb_L", "Amb_R"]):
            layout[i].name = n
        layout[3].name, layout[4].name = "Keys.L", "Keys.R"
        core.auto_stereo(layout)
        return layout

    def test_scan(self):
        self.assertEqual((self.rec.channels, self.rec.subtype, len(self.rec.files)), (32, "PCM_24", 3))
        self.assertEqual(self.rec.frames, len(self.audio))

    def test_plan(self):
        tracks = core.plan_tracks(self.layout(), 32)
        names = [t.filename for t in tracks]
        self.assertIn("04_05-Keys.wav", names)
        self.assertIn("08_09-Amb.wav", names)
        self.assertEqual(core.plan_tracks(self.layout(), 32, core.CARD_OFFSET)[0].filename,
                         "33-Track33.wav")

    def test_extract_is_bit_exact_and_drops_silence(self):
        out = self.root / "out"
        tracks = core.plan_tracks(self.layout(), 32)
        results = core.extract(self.rec, tracks, out, drop_silent=True)
        dropped = {r.track.filename for r in results if not r.kept}
        # digital silence (08_09) and preamp noise with a spike (03) are both silent
        self.assertEqual(dropped, {"03-Unused.wav", "08_09-Amb.wav"})
        for r in results:
            if r.kept:
                got, _ = sf.read(r.path, dtype="int32", always_2d=True)
                np.testing.assert_array_equal(got, self.audio[:, list(r.track.columns)])
                self.assertEqual(sf.info(str(r.path)).subtype, "PCM_24")
        listed = core.tracklist_path(self.rec, out).read_text().split()
        self.assertEqual(len(listed), sum(r.kept for r in results))
        self.assertFalse(list((out / self.rec.name).glob(".*.partial")))

    def test_cancel_leaves_no_files(self):
        ev = threading.Event()
        out = self.root / "out"
        with self.assertRaises(core.Cancelled):
            core.extract(self.rec, core.plan_tracks(self.layout(), 32), out, cancel=ev,
                         on_progress=lambda n: ev.set())
        self.assertEqual([p.name for p in (out / self.rec.name).iterdir()], [])

    def test_two_cards_into_one_folder(self):
        other = make_recording(self.root / "B" / "X_LIVE" / "4A1B2C3D", seed=2)
        rec_b = core.scan(self.root / "B" / "X_LIVE")[0][0]
        out = self.root / "out"
        layout = core.new_layout()
        self.assertEqual(core.suggest_offset([self.rec], out), (None, []))
        core.extract(self.rec, core.plan_tracks(layout, 32, 0), out, offset=0)
        # the same card again keeps 1–32; the other card is offered 33–64
        self.assertEqual(core.suggest_offset([self.rec], out)[0], 0)
        offset, todo = core.suggest_offset([rec_b], out)
        self.assertEqual((offset, [r.name for r in todo]), (core.CARD_OFFSET, ["4A1B2C3D"]))
        core.extract(rec_b, core.plan_tracks(layout, 32, offset), out, offset=offset)
        listed = core.tracklist_path(self.rec, out).read_text().split()
        self.assertEqual((len(listed), listed[0], listed[-1]), (64, "01-Track01.wav", "64-Track64.wav"))
        self.assertEqual(len(other), rec_b.frames)

    def test_space_needed(self):
        tracks = core.plan_tracks(core.new_layout(), 32)
        need, free = core.space_needed([(self.rec, tracks)], self.root / "not" / "yet")
        self.assertGreater(need, self.rec.frames * 3 * 32)
        self.assertGreater(free, 0)


class NameTests(unittest.TestCase):
    def test_clipboard(self):
        self.assertEqual(core.names_from_clipboard("1\tKick\n2\tSnare\n\n4\tTom\n"),
                         ["Kick", "Snare", "", "Tom"])

    def test_txt(self):
        self.assertEqual(core.names_from_txt("# drums\nKick\n\nSnare\n"), ["Kick", "Snare"])

    def test_snap(self):
        with tempfile.TemporaryDirectory() as d:
            snap = Path(d) / "show.snap"
            make_snap(snap)
            layout = core.layout_from_snap(snap)
        got = {k + 1: (c.name, c.source, c.enabled) for k, c in enumerate(layout[:34])}
        self.assertEqual(got[1], ("Kick", "Ch 1", True))
        self.assertEqual(got[3], ("", "Ch 3", True))                 # channel without a name
        self.assertEqual(got[4][:2], ("OH.L", "Ch 4"))               # stereo input
        self.assertEqual(got[5][:2], ("OH.R", "Ch 4"))
        self.assertEqual(got[6][:2], ("Click", "Ch 7"))              # card track 6 ← USB 3
        self.assertEqual(got[12][:2], ("Lead Vox", "Ch 9"))          # first channel wins
        self.assertIn("also used by Ch 10", layout[11].source_info)
        self.assertEqual(got[13][:2], ("Spare mic", "In A 12"))      # no channel: input name
        self.assertEqual(got[33][:2], ("Main.L", "Main 1"))
        self.assertEqual(got[20], ("", "OFF", False))
        self.assertTrue(layout[3].stereo and layout[7].stereo and layout[32].stereo)
        files = [t.filename for t in core.plan_tracks(layout, 32)]
        self.assertEqual(files[:5], ["01-Kick.wav", "02-Snare.wav", "03-Track03.wav",
                                     "04_05-OH.wav", "06-Click.wav"])


if __name__ == "__main__":
    unittest.main()
