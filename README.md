# WING Tracks Extractor

Splits Behringer WING SD card (X-LIVE) recordings into individual WAV tracks, with your channel names and stereo pairs. A macOS app, with a command-line version for scripting.

![WING Tracks Extractor](docs/screenshot-3.2.png)

- **Bit-exact:** tracks keep the recording's own format (24-bit PCM, 48 kHz) and are not converted.
- **One read pass:** all tracks are written at once. Multi-file recordings (split at 4 GB) are joined automatically.
- **Named tracks and stereo pairs:** type the names, paste a whole column from Excel or Notes with ⌘V, import a `tracks.txt`, or import them from a WING `.snap`. `X.L` + `X.R` become one stereo file. Name sets can be saved as presets.
- **Preview before you extract:** the *File* column shows exactly which files will be created.
- **Free-space check:** you are warned before extracting if the destination is too small.
- **Skip silent tracks** (optional): unused channels are not saved. This covers digital silence and inputs that carry only preamp noise.
- **SD card aware:** an inserted card with an `X_LIVE` folder is picked up automatically, and ⏏ ejects it.
- **64-channel recordings from two cards:** see [below](#64-channel-recordings-two-cards).
- **No ffmpeg or other dependencies:** everything is inside the app.
- **Portable:** run it from a USB stick, and settings and presets stay on the stick.

Requires macOS 14.4 or later on Apple Silicon.

## Install

Download `WING-Tracks-Extractor-macOS-arm64.zip` from [Releases](../../releases), unzip it and move the app to Applications or to a USB stick.

The app is not signed with an Apple Developer ID, so macOS blocks it on first launch. Clear the quarantine flag once:

```bash
xattr -rc "/Applications/WING Tracks Extractor.app"
```

Or right-click the app → **Open**, or go to **System Settings → Privacy & Security → Open Anyway**.

## Use

1. Insert the SD card, or choose or drag in an `X_LIVE` folder or a single recording folder.
2. Tick the recordings to extract.
3. Set channel names and stereo pairs. You can pick a preset, or import names from a `tracks.txt` or a WING `.snap` from the **⋯** menu. The **Names** list shows which preset or file the names came from.
4. Choose a destination and press **Extract**.

Each recording goes into its own folder. A `<recording>_tracks.txt` file next to that folder lists the extracted files:

```
Destination/
  0000A1F2/
    01-Kick.wav
    02-Snare.wav
    05_06-OH.wav        ← stereo pair
    …
  0000A1F2_tracks.txt
```

### Channel range 1–32 / 33–64

A recording folder holds up to 32 tracks. **1–32 / 33–64** selects which channel numbers and names those tracks map to. Any card can hold 1–32: for example, a show of up to 32 channels recorded only on card 2.

### 64-channel recordings (two cards)

When recording to both cards, each card gets a folder with the same name. Most card readers take one card at a time, so extract them one after the other into the same destination:

1. Insert the first card, choose **1–32**, extract, then press ⏏.
2. Insert the second card. The app recognises that the destination already has this recording's 1–32 from a different card. It switches to **33–64** and selects that recording, so you only press **Extract**.

The app keeps a small `.wing-extractor.json` in each output folder to tell the two cards apart, so inserting the same card again never relabels it.

### tracks.txt

One name per line, in channel order. Lines starting with `#` are ignored. Consecutive `.L` / `.R` names (also `_L`/`_R`, `-L`/`-R`, ` L`/` R`) become a stereo pair. Channels without a name become `TrackNN`. See [examples/tracks.txt](examples/tracks.txt).

### Names from a WING snapshot (.snap)

**⋯ → Import Names from WING .snap…** (or drag a `.snap` onto the window) follows each card track's source in the snapshot:
- input → the channel that uses it → the channel name (stereo inputs get `.L`/`.R`)
- Main/Bus outputs → the bus name
- `OFF` tracks are unticked

The **Console** column shows which console channel each track came from, for example `Ch 6`. Hover over it to see the whole route, for example `A 8 → Ch 6 “Bass”`.

The names are only right if the snapshot matches the console when the recording was made, so check them in the table before extracting. Nothing is imported automatically.

### Portable mode

When the app runs from an external drive, such as a USB stick, it keeps its settings and presets in a `WING Tracks Extractor Data` folder next to itself. On the internal disk it uses `~/Library` as usual.

## Command line

The same engine without the window, from source:

```bash
python -m wing_extractor.cli "/Volumes/NO NAME/X_LIVE" ~/Music/WING --names tracks.txt
```

| Option | |
|---|---|
| `--names FILE` | track names `.txt` or a WING `.snap` |
| `--preset FILE` | preset `.json` saved by the app |
| `--channels 1-32\|33-64` | channel range (default `1-32`) |
| `-s, --select 1,3,5-8` | only these tracks of the recording |
| `--only REC …` | only these recordings |
| `--drop-silent` | skip silent tracks |
| `--dry-run` | show what would be extracted, write nothing |

## Build from source

Use a Python 3.12+ that is not tied to your macOS version, for example `uv python install 3.14`. Homebrew's Python produces an app that only runs on the macOS it was built on.

```bash
python3 -m venv env
env/bin/pip install -r requirements.txt
env/bin/python run.py                                         # run
env/bin/pyinstaller --noconfirm "WING Tracks Extractor.spec"  # build dist/WING Tracks Extractor.app
```

Code layout: `wing_extractor/core.py` contains all audio logic and no UI. `gui.py` is the PyQt6 window, and `cli.py` is the command line.

Tests use synthetic recordings and snapshots:

```bash
env/bin/python -m unittest discover tests
```

## Earlier versions

v2.1 and earlier were a bash script built on ffmpeg (`wing_tracks_extract.command`). It is still available in the [2.1 release](../../releases/tag/2.1) and in the git history.

## License

MIT
