"""WING X-LIVE ierakstu sadalīšana atsevišķos trekos.

Šis modulis neko nezina par Qt un neizmanto ffmpeg: WAV faili tiek lasīti
blokos ar soundfile un katrs kanāls (vai stereo pāris) uzreiz rakstīts savā failā.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

import numpy as np
import soundfile as sf

MAX_CHANNELS = 64          # divas kartes x 32 kanāli
CARD_OFFSET = 32           # diapazons 33–64: ieraksta 1. treks = 33. kanāls
# Kluss treks: vidējais līmenis (RMS) zem SILENCE_RMS_DB un maksimums zem SILENCE_PEAK_DB.
# Nepieslēgtai ieejai ar ieslēgtu priekšpastiprinātāju ir troksnis ap −110 dBFS RMS
# un pa retai smailei līdz ~−75 dBFS, tāpēc tikai maksimums nav uzticams kritērijs.
# Īsta skaņa pat vienā īsā dziesmā garā ierakstā dod RMS ap −40…−60 dBFS.
SILENCE_RMS_DB = -85.0
SILENCE_PEAK_DB = -50.0
_BLOCK_FRAMES = 1 << 16
_BYTES_PER_SAMPLE = {"PCM_U8": 1, "PCM_S8": 1, "PCM_16": 2, "PCM_24": 3,
                     "PCM_32": 4, "FLOAT": 4, "DOUBLE": 8}
_STEREO_RE = re.compile(r"^(?P<base>.+?)(?P<sep>[._\- ])(?P<side>[LR])$")


# ─── Ieraksti ────────────────────────────────────────────────────────────────

class RecordingError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class Recording:
    name: str
    path: Path
    files: list[Path]
    channels: int
    samplerate: int
    subtype: str
    frames: int
    modified: datetime

    @property
    def duration(self) -> float:
        return self.frames / self.samplerate if self.samplerate else 0.0


def wav_files(folder: Path) -> list[Path]:
    """WAV faili mapē pēc kārtas. `._*` ir macOS metadati uz FAT kartēm, tos izlaižam."""
    return sorted(p for p in folder.iterdir()
                  if p.suffix.lower() == ".wav" and not p.name.startswith("."))


def read_recording(folder: Path) -> Recording:
    files = wav_files(folder)
    if not files:
        raise RecordingError("no WAV files")
    infos = []
    for f in files:
        try:
            infos.append(sf.info(str(f)))
        except Exception as e:  # bojāts vai nepabeigts fails
            raise RecordingError(f"{f.name}: {e}") from e
    first = infos[0]
    for f, i in zip(files, infos):
        if (i.channels, i.samplerate, i.subtype) != (first.channels, first.samplerate, first.subtype):
            raise RecordingError(f"{f.name}: format differs from {files[0].name}")
    return Recording(
        name=folder.name,
        path=folder,
        files=files,
        channels=first.channels,
        samplerate=first.samplerate,
        subtype=first.subtype,
        frames=sum(i.frames for i in infos),
        modified=datetime.fromtimestamp(folder.stat().st_mtime),
    )


def scan(root: Path) -> tuple[list[Recording], list[tuple[str, str]]]:
    """Atgriež (ieraksti, kļūdas). `root` var būt X_LIVE mape vai viena ieraksta mape."""
    root = Path(root)
    if wav_files(root):
        return [read_recording(root)], []
    recordings, errors = [], []
    for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        try:
            recordings.append(read_recording(d))
        except RecordingError as e:
            if wav_files(d):           # tukšas mapes vienkārši ignorējam
                errors.append((d.name, str(e)))
    recordings.sort(key=lambda r: r.modified)
    return recordings, errors


def find_xlive_roots(volumes: Path = Path("/Volumes")) -> list[Path]:
    """Pievienotās kartes/diski, kuros ir X_LIVE mape."""
    try:
        vols = sorted(volumes.iterdir())
    except OSError:
        return []
    roots = []
    for v in vols:
        try:
            if (v / "X_LIVE").is_dir():
                roots.append(v / "X_LIVE")
        except OSError:
            pass
    return roots


# ─── Kanālu izkārtojums ──────────────────────────────────────────────────────

@dataclass
class Channel:
    name: str = ""
    enabled: bool = True
    stereo: bool = False       # savienots ar nākamo kanālu
    source: str = ""           # pults avots no .snap, piem. "Ch 6"
    source_info: str = ""      # visa ķēde, piem. "A 8 → Ch 6 “Bass”"


Layout = list[Channel]


def new_layout(size: int = MAX_CHANNELS) -> Layout:
    return [Channel() for _ in range(size)]


def ensure_size(layout: Layout, size: int) -> None:
    layout.extend(Channel() for _ in range(size - len(layout)))


def layout_to_dict(layout: Layout) -> dict:
    return {"version": 1, "channels": [asdict(c) for c in layout]}


def layout_from_dict(data: dict) -> Layout:
    layout = [Channel(**{k: c[k] for k in ("name", "enabled", "stereo", "source", "source_info") if k in c})
              for c in data.get("channels", [])]
    ensure_size(layout, MAX_CHANNELS)
    return layout


def names_from_txt(text: str) -> list[str]:
    """Vecais formāts: viens nosaukums rindā, tukšās un `#` rindas izlaiž."""
    return [s for s in (line.strip() for line in text.splitlines())
            if s and not s.startswith("#")]


def layout_from_snap(path: Path) -> Layout:
    """Kartes treku nosaukumi no WING pults .snap (JSON) faila.

    Katram kartes izejas trekam (io.out.CRD.1–64) seko tā avotam:
      ieeja → kanāls, kas to izmanto → kanāla nosaukums (stereo ieejai .L/.R)
      Main/Bus/Matrix → kopnes nosaukums .L/.R
      neviens kanāls → ieejas nosaukums;  OFF → netiek ierakstīts (atslēgts)
    Rezultāts atbilst pultij tikai tad, ja snap atbilst stāvoklim ieraksta brīdī,
    tāpēc tas tiek ielādēts tabulā pārbaudei, nevis lietots automātiski.
    """
    d = json.loads(Path(path).read_text("utf-8"))["ae_data"]
    ins = d.get("io", {}).get("in", {})
    crd = d.get("io", {}).get("out", {}).get("CRD", {})

    def in_name(g, i):
        return str(ins.get(g, {}).get(str(i), {}).get("name", "")).strip()

    # ieeja → kanāli, kas to izmanto: (etiķete, nosaukums, puse)
    users: dict[tuple[str, int], list[tuple[str, str, str]]] = {}
    for kind, label in (("ch", "Ch"), ("aux", "Aux")):
        for n, ch in sorted(d.get(kind, {}).items(), key=lambda kv: int(kv[0])):
            src = ch.get("in", {})
            c = src.get("conn", {})
            g, i = (c.get("altgrp"), c.get("altin")) if src.get("set", {}).get("altsrc") else \
                   (c.get("grp"), c.get("in"))
            if not g or g == "OFF" or not i:
                continue
            name = str(ch.get("name", "")).strip()
            if ins.get(g, {}).get(str(i), {}).get("mode") == "ST":
                users.setdefault((g, i), []).append((f"{label} {n}", name, "L"))
                users.setdefault((g, i + 1), []).append((f"{label} {n}", name, "R"))
            else:
                users.setdefault((g, i), []).append((f"{label} {n}", name, ""))

    layout = new_layout()
    for k, ch in enumerate(layout[:MAX_CHANNELS], 1):
        src = crd.get(str(k), {})
        g, i = src.get("grp", "OFF"), src.get("in") or 0
        if g == "OFF" or not i:
            ch.enabled = False
            ch.source, ch.source_info = "OFF", "Card output is OFF in the snapshot"
            continue
        where = f"{g} {i}"
        bus = d.get(g.lower()) if g in ("MAIN", "BUS", "MTX") else None
        if bus is not None:                 # stereo kopne: 1/2 = 1. kopne L/R
            num, side = (i + 1) // 2, "L" if i % 2 else "R"
            name = str(bus.get(str(num), {}).get("name", "")).strip()
            ch.name = f"{name}.{side}" if name else ""
            ch.source = f"{g.capitalize()} {num}"
            ch.source_info = f"{where} → {ch.source} “{name}” {side}"
        elif users.get((g, i)):
            label, name, side = users[(g, i)][0]
            name = name or in_name(g, i)
            ch.name = f"{name}.{side}" if name and side else name
            ch.source = label
            ch.source_info = f"{where} → {label} “{name}”" + (f" {side}" if side else "")
            others = [u[0] for u in users[(g, i)][1:]]
            if others:
                ch.source_info += f"  (also used by {', '.join(others)})"
        else:
            ch.name = in_name(g, i)
            ch.source = f"In {where}"
            ch.source_info = f"{where}: no channel uses this input, so the input name is used"
    auto_stereo(layout)
    return layout


def names_from_clipboard(text: str) -> list[str]:
    """Kolonna no Excel/Numbers/Notes. Tukšās šūnas saglabā pozīciju.
    Ja rindā ir vairākas šūnas (piem. "1<TAB>Kick"), ņem pirmo, kas nav tikai skaitlis."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    names = []
    for line in lines:
        cells = [c.strip() for c in line.split("\t")]
        names.append(next((c for c in cells if c and not c.isdigit()), ""))
    return names


def stereo_side(name: str) -> tuple[str, str, str] | None:
    """'Keys.L' -> ('Keys', '.', 'L')"""
    m = _STEREO_RE.match(name.strip())
    return (m["base"], m["sep"], m["side"]) if m else None


def auto_stereo(layout: Layout, start: int = 0, end: int | None = None) -> None:
    """Atzīmē stereo pārus pēc nosaukumiem (X.L + X.R, X_L + X_R, ...) diapazonā."""
    end = len(layout) if end is None else min(end, len(layout))
    for i in range(start, end):
        layout[i].stereo = False
    i = start
    while i < end - 1:
        a, b = stereo_side(layout[i].name), stereo_side(layout[i + 1].name)
        if a and b and a[2] == "L" and b == (a[0], a[1], "R"):
            layout[i].stereo = True
            i += 2
        else:
            i += 1


def is_right_of_pair(layout: Layout, idx: int) -> bool:
    return idx > 0 and layout[idx - 1].stereo


def sanitize(name: str) -> str:
    name = "".join("_" if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in name)
    return name.strip().lstrip(".") or "_"


@dataclass(frozen=True)
class Track:
    columns: tuple[int, ...]   # kanālu indeksi ieraksta failā (no 0)
    label: str                 # "03" vai "03_04"
    name: str

    @property
    def filename(self) -> str:
        return f"{self.label}-{self.name}.wav"


def plan_tracks(layout: Layout, channels: int, offset: int = 0) -> list[Track]:
    """Kuri treki tiks izveidoti ierakstam ar `channels` kanāliem."""
    ensure_size(layout, offset + channels)
    tracks, i = [], 0
    while i < channels:
        ch, n = layout[offset + i], offset + i + 1
        if ch.stereo and i + 1 < channels:
            if ch.enabled:
                side = stereo_side(ch.name)
                name = side[0] if side else ch.name.strip()
                tracks.append(Track((i, i + 1), f"{n:02d}_{n + 1:02d}",
                                    sanitize(name or f"Track{n:02d}")))
            i += 2
            continue
        if ch.enabled:
            tracks.append(Track((i,), f"{n:02d}", sanitize(ch.name or f"Track{n:02d}")))
        i += 1
    return tracks


# ─── Izvilkšana ──────────────────────────────────────────────────────────────

@dataclass
class TrackResult:
    track: Track
    path: Path
    peak_db: float
    rms_db: float
    kept: bool

    @property
    def silent(self) -> bool:
        return is_silent(self.peak_db, self.rms_db)


def is_silent(peak_db: float, rms_db: float) -> bool:
    return rms_db < SILENCE_RMS_DB and peak_db < SILENCE_PEAK_DB


def _db(x: float) -> float:
    return float(20 * np.log10(x)) if x > 0 else float("-inf")


def estimate_bytes(rec: Recording, tracks: Iterable[Track]) -> int:
    """Cik vietas aizņems treki (pirms klusuma izlaišanas)."""
    bps = _BYTES_PER_SAMPLE.get(rec.subtype, 4)
    return sum(rec.frames * bps * len(t.columns) + 4096 for t in tracks)


def space_needed(jobs: Iterable[tuple[Recording, list[Track]]], out_root: Path) -> tuple[int, int]:
    """(vajadzīgie baiti, brīvie baiti) mērķa diskā. Faili, kas tiks pārrakstīti,
    atbrīvo savu vietu, tāpēc to izmērs tiek atskaitīts."""
    need = 0
    for rec, tracks in jobs:
        need += estimate_bytes(rec, tracks)
        for p in output_paths(rec, tracks, out_root):
            try:
                need -= p.stat().st_size
            except OSError:
                pass
    probe = Path(out_root)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return max(need, 0), shutil.disk_usage(probe).free


def output_dir(rec: Recording, out_root: Path) -> Path:
    return Path(out_root) / rec.name


def tracklist_path(rec: Recording, out_root: Path) -> Path:
    """Treku saraksts blakus ieraksta mapei: <mērķis>/<ieraksts>_tracks.txt"""
    return Path(out_root) / f"{rec.name}_tracks.txt"


def write_tracklist(rec: Recording, out_root: Path) -> Path:
    """Saraksts atspoguļo visus mapē esošos trekus, nevis tikai pēdējo izvilkšanu:
    ierakstot divās kartēs, 1–32 un 33–64 tiek izvilkti atsevišķi uz to pašu mapi."""
    path = tracklist_path(rec, out_root)
    out_dir = output_dir(rec, out_root)
    lines = sorted(p.name for p in out_dir.glob("*.wav") if not p.name.startswith("."))
    path.write_text("\n".join(lines) + ("\n" if lines else ""), "utf-8")
    return path


def output_paths(rec: Recording, tracks: Iterable[Track], out_root: Path) -> list[Path]:
    d = output_dir(rec, out_root)
    return [d / t.filename for t in tracks]


# ─── Divu karšu ieraksti ─────────────────────────────────────────────────────
#
# Ierakstot abās kartēs, katrā ir vienādi nosaukta mape (1–32 un 33–64).
# Kartes parasti lasa pa vienai, tāpēc izvilkšana notiek divos piegājienos uz
# vienu mērķa mapi. Lai pēc kartes nomaiņas zinātu, kurš diapazons vēl trūkst,
# mērķa mapē glabājam katra jau izvilktā diapazona avota "nospiedumu".

SOURCES_FILE = ".wing-extractor.json"


def fingerprint(rec: Recording) -> str:
    """Īss avota nospiedums: failu izmēri + 64 KiB no pirmā faila vidus.
    Abas kartes ieraksta citus kanālus, tāpēc to audio (un nospiedumi) atšķiras."""
    h = hashlib.sha1()
    sizes = [f.stat().st_size for f in rec.files]
    h.update(repr(sizes).encode())
    with open(rec.files[0], "rb") as fh:
        fh.seek(sizes[0] // 2)
        h.update(fh.read(1 << 16))
    return h.hexdigest()[:16]


def _read_sources(out_dir: Path) -> dict[str, str]:
    try:
        return json.loads((out_dir / SOURCES_FILE).read_text("utf-8")).get("ranges", {})
    except (OSError, ValueError, AttributeError):
        return {}


def _remember_source(rec: Recording, out_dir: Path, offset: int) -> None:
    ranges = _read_sources(out_dir)
    ranges[str(offset)] = fingerprint(rec)
    (out_dir / SOURCES_FILE).write_text(json.dumps({"ranges": ranges}, indent=1), "utf-8")


def suggest_offset(recs: list[Recording], out_root: Path) -> tuple[int | None, list[Recording]]:
    """Kuru diapazonu lietot šiem ierakstiem, ņemot vērā to, kas jau ir mērķī.

    Atgriež (nobīde vai None, ieraksti, kuriem mērķī ir tikai otra puse).
    - tas pats avots jau izvilkts → tā paša diapazona nobīde (atkārtota izvilkšana)
    - mērķī ir tikai otrs diapazons no cita avota → trūkstošā diapazona nobīde
    Ja ieraksti norāda uz dažādiem diapazoniem, atgriež None.
    """
    votes: set[int] = set()
    other_half: list[Recording] = []
    for rec in recs:
        ranges = _read_sources(output_dir(rec, out_root))
        if not ranges:
            continue
        try:
            fp = fingerprint(rec)
        except OSError:
            continue
        same = [int(k) for k, v in ranges.items() if v == fp]
        if same:
            votes.add(same[0])
        elif set(ranges) == {"0"}:
            votes.add(CARD_OFFSET)
            other_half.append(rec)
        elif set(ranges) == {str(CARD_OFFSET)}:
            votes.add(0)
            other_half.append(rec)
    if len(votes) != 1:
        return None, []
    return votes.pop(), other_half


def extract(rec: Recording, tracks: list[Track], out_root: Path, *,
            offset: int = 0,
            on_progress: Callable[[int], None] | None = None,
            cancel: threading.Event | None = None,
            drop_silent: bool = False) -> list[TrackResult]:
    """Viena lasīšanas gājienā raksta visus trekus.

    Faili vispirms tiek rakstīti kā slēpti `.partial` un pārdēvēti tikai beigās,
    tāpēc atcelšana vai kļūda neatstāj pusgatavus failus.
    `on_progress` saņem jau apstrādāto kadru skaitu.
    Beigās blakus ieraksta mapei tiek ierakstīts `<ieraksts>_tracks.txt`.
    """
    out_dir = output_dir(rec, out_root)
    out_dir.mkdir(parents=True, exist_ok=True)

    is_float = rec.subtype in ("FLOAT", "DOUBLE")
    dtype = {"FLOAT": "float32", "DOUBLE": "float64"}.get(rec.subtype, "int32")
    full_scale = 1.0 if is_float else float(2 ** 31)
    # Klasiskais WAV beidzas pie 4 GiB; ļoti gariem stereo trekiem vajag RF64.
    bps = _BYTES_PER_SAMPLE.get(rec.subtype, 4)
    container = "RF64" if rec.frames * bps * 2 > 0xFFFF_0000 else "WAV"

    finals = [out_dir / t.filename for t in tracks]
    temps = [out_dir / f".{t.filename}.partial" for t in tracks]
    columns = [list(t.columns) for t in tracks]
    peaks = np.zeros(rec.channels, dtype=np.float64)
    sumsq = np.zeros(rec.channels, dtype=np.float64)
    outs: list[sf.SoundFile] = []

    try:
        for t, tmp in zip(tracks, temps):
            outs.append(sf.SoundFile(str(tmp), "w", samplerate=rec.samplerate,
                                     channels=len(t.columns), subtype=rec.subtype,
                                     format=container))
        done = 0
        for f in rec.files:
            with sf.SoundFile(str(f)) as src:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled
                    block = src.read(_BLOCK_FRAMES, dtype=dtype, always_2d=True)
                    if not len(block):
                        break
                    for out, cols in zip(outs, columns):
                        out.write(block[:, cols])
                    hi = block.max(axis=0).astype(np.float64)
                    lo = block.min(axis=0).astype(np.float64)
                    np.maximum(peaks, np.maximum(hi, -lo), out=peaks)
                    fb = block.astype(np.float64)
                    sumsq += np.einsum("ij,ij->j", fb, fb)
                    done += len(block)
                    if on_progress:
                        on_progress(done)
        for out in outs:
            out.close()
    except BaseException:
        for out in outs:
            out.close()
        for tmp in temps:
            tmp.unlink(missing_ok=True)
        raise

    results = []
    for t, tmp, final in zip(tracks, temps, finals):
        peak_db = _db(max(peaks[c] for c in t.columns) / full_scale)
        rms_db = _db(max(np.sqrt(sumsq[c] / max(rec.frames, 1)) for c in t.columns) / full_scale)
        keep = not (drop_silent and is_silent(peak_db, rms_db))
        if keep:
            os.replace(tmp, final)
        else:
            tmp.unlink(missing_ok=True)
        results.append(TrackResult(t, final, peak_db, rms_db, keep))
    write_tracklist(rec, out_root)
    _remember_source(rec, out_dir, offset)
    return results
