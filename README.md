# image-metadata

A small Python CLI to **read** and **write** image metadata — specifically the
**date taken** and the **location** — across `jpg`, `png`, `heic`, and RAW files
(CR2/CR3/NEF/ARW/RAF/ORF/RW2/DNG/…) taken with cameras and phones.

It wraps **ExifTool** (via [PyExifTool](https://github.com/sylikc/pyexiftool)) because
ExifTool is the only practical way to write EXIF to HEIC and RAW; pure-Python libraries
can't.

## Requirements

1. **The ExifTool binary** (this is separate from the pip package):
   ```bash
   sudo apt-get install libimage-exiftool-perl   # Debian / Ubuntu / WSL
   brew install exiftool                          # macOS
   # or download from https://exiftool.org
   exiftool -ver                                  # verify
   ```
2. **Python deps** (a venv is already set up in `.venv/`):
   ```bash
   .venv/bin/pip install -r requirements.txt
   ```

## Usage

Run via the venv's Python:

```bash
.venv/bin/python image_metadata.py <get|set> SOURCE [options]
```

### Read metadata

```bash
.venv/bin/python image_metadata.py get ./photos
.venv/bin/python image_metadata.py get ./photos --json
```

### Write metadata

> **`set` is a DRY RUN by default** — it prints what it would change and writes nothing.
> Add `--apply` to actually modify files. Editing is **in place** (no `_original` backups).

**Date taken** — either a constant, or extracted from each image's parent folder name
(the leading `YYYY-MM-DD`, e.g. a folder named
`2026-03-03_DVbc_O4jvMauvvRVrxZK67vawJWrBWRpQKZKAA0` → `2026-03-03`):

```bash
# constant date
.venv/bin/python image_metadata.py set ./photos --date 2026-03-03 --apply

# date from each subfolder's name
.venv/bin/python image_metadata.py set ./photos --date-from-folder --apply
```

For folders named `YYYY-MM-DD_<instagram-shortcode…>`, you can instead derive the **full
date + time** (and write the matching EXIF UTC-offset tags) by decoding the shortcode into
the post's creation timestamp:

```bash
# decodes the post date+time; --id-tz sets the local timezone (default America/Santiago)
.venv/bin/python image_metadata.py set ./photos --datetime-from-folder-id --id-tz America/Santiago --apply
```

Time defaults to `12:00:00` (noon) so timezone offsets can't roll the date back a day.
Override with `--time HH:MM:SS`.

**Location** — set GPS coordinates and/or textual place fields, either explicitly…

```bash
.venv/bin/python image_metadata.py set ./photos \
    --gps=-33.4489,-70.6693 \
    --city Santiago --state "Región Metropolitana" --country Chile --apply
```

> **Negative coordinates:** use the `--gps=LAT,LON` form (with `=`), not `--gps -33...`.
> A value starting with `-` is otherwise read as another flag. This matters for the
> southern/western hemisphere (e.g. Chile). The `--maps-url` path avoids this entirely.

…**or from a Google Maps share URL** (the script follows the short link, extracts the
coordinates, and reverse-geocodes the city/state/country/place):

```bash
.venv/bin/python image_metadata.py set ./photos \
    --maps-url "https://maps.app.goo.gl/abc123XYZ" --apply
```

Date and location can be combined in one run, e.g.:

```bash
.venv/bin/python image_metadata.py set ./photos \
    --date-from-folder --maps-url "https://maps.app.goo.gl/abc123XYZ" --apply
```

Explicit `--gps`/`--city`/`--state`/`--country`/`--sublocation` flags override the values
derived from `--maps-url`.

### Config defaults

The top of `image_metadata.py` has a `CONFIG` block (`SOURCE_FOLDER`, `DATE_TAKEN`,
`MAPS_URL`, `GPS_LATITUDE`, …). Edit those for a fixed "set it and forget it" workflow;
command-line flags always override them.

## Notes & caveats

- **In-place + RAW is irreversible.** RAW originals are often your only copy. The dry-run
  default and per-file processing exist for this reason — **test on copies of a few RAW
  files first.**
- **HEIC/RAW are verified by you, not pre-tested here.** JPEG and PNG roundtrips were
  tested directly; HEIC and RAW use the *same* exiftool code path but weren't tested (no
  samples were available). Confirm on copies of your own files before a bulk run:
  ```bash
  mkdir -p _check && cp ~/photo.HEIC ~/photo.CR2 _check/   # use your real files
  .venv/bin/python image_metadata.py set ./_check --date 2026-03-03 --gps=-33.45,-70.66 --apply
  exiftool -AllDates -GPSPosition -City ./_check/photo.HEIC ./_check/photo.CR2
  ```
- **Per-file isolation:** files are processed one at a time, so a single bad file never
  aborts the batch. Each file's outcome is reported and tallied in a final summary:
  `✓` written, `~` exiftool made no change, `✗` failed (with exiftool's error message).
- **RAW writes** succeed for most formats (CR2/CR3/NEF/ARW/ORF/RAF/RW2/DNG…). A file that
  exiftool refuses over a *minor* error is reported as `✗ failed` (not silently skipped).
  Re-run with **`--ignore-minor`** (exiftool `-m`) to push those writes through.
- **PNG** EXIF support needs a recent exiftool; the portable XMP date is written regardless.
- **Maps URL** needs network access. Reverse geocoding uses the free
  [Nominatim](https://nominatim.openstreetmap.org/) service (one request per run, within its
  usage policy). Coordinates come straight from the URL and don't need it.

## Supported extensions

`jpg jpeg png heic heif tif tiff webp cr2 cr3 nef arw raf orf rw2 dng pef srw`
(override with `--ext jpg,png,heic`).
