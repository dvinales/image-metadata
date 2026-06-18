# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-file Python CLI (`image_metadata.py`) that reads and writes image **date taken** and **location** metadata across jpg/png/heic/raw, by wrapping the **ExifTool** binary via PyExifTool. There is no package, build step, lint config, or test suite.

## Environment & commands

- **The `exiftool` binary is a required external dependency**, separate from the pip packages. Without it the tool exits with install instructions. Install with `sudo apt-get install libimage-exiftool-perl` (Debian/WSL) or `brew install exiftool`; verify with `exiftool -ver`.
- Python deps live in the project venv. Install: `.venv/bin/pip install -r requirements.txt` (PyExifTool, requests).
- Always invoke through the venv: `.venv/bin/python image_metadata.py <get|set> SOURCE [options]`.
- Syntax check (closest thing to a "build"): `.venv/bin/python -m py_compile image_metadata.py`.
- **Verification convention:** there are no unit tests. Validate changes by running the tool and **cross-checking the result with the `exiftool` CLI directly** (e.g. `exiftool -AllDates -GPSPosition -City <file>`), so the check is independent of the code being tested. Generate fixtures by copying real jpg/png files; HEIC/RAW need user-supplied samples.

## Architecture (the write pipeline)

`set` flows through three stages — read these together to understand a change:

1. **Date resolution** (`date_for_file` / `folder_id_datetime`): three mutually-exclusive modes produce an EXIF datetime string + optional UTC offset:
   - `--date YYYY-MM-DD` (constant) — time from `--time`, default **noon** (`12:00:00`, chosen so a negative-TZ viewer can't roll the date back a day).
   - `--date-from-folder` — parses the leading `YYYY-MM-DD` from each image's **immediate parent folder** name.
   - `--datetime-from-folder-id` — decodes an Instagram shortcode (first 11 chars after the date prefix) → media id → post timestamp, converted to local time via `zoneinfo` (`--id-tz`, default `America/Santiago`, so DST is handled). Also yields the EXIF offset.
2. **Location resolution** (`resolve_location` → `resolve_maps_url`): `--maps-url` expands a `maps.app.goo.gl` short link, parses coords (prefers `!3d/!4d`, then `@lat,lon`, then query params), and reverse-geocodes via **Nominatim** (one request per run; a descriptive `User-Agent` is required). The result seeds a `Location`; explicit `--gps`/`--city`/etc. flags override individual fields.
3. **Tag building + write** (`build_tags` → `cmd_set` loop): `build_tags` is the single place that maps resolved values to exiftool tags — `AllDates` (sets DateTimeOriginal+CreateDate+ModifyDate together), `OffsetTime*`, GPS as **absolute value + explicit N/S/E/W ref**, and textual place as **XMP group tags** (`XMP:City/State/Country/Location`, chosen for cross-format portability). Each file is written individually inside one `ExifToolHelper` (stay_open) so a single bad file doesn't abort the batch.

The CONFIG block at the top of the file mirrors the CLI flags; **CLI flags override the constants**.

## Conventions & gotchas

- **`set` is dry-run by default.** It prints planned changes and writes nothing unless `--apply` is passed.
- **Writes are in place** (`-overwrite_original -P`, mtime preserved) with **no `_original` backups** — irreversible. There is no undo.
- **Per-file outcome is detected from exiftool's stdout** (`"N image files updated"` vs `"Nothing to do"`), *not* stderr — PyExifTool does not reliably surface stderr warnings in stay_open mode. Fatal failures come through as `ExifToolExecuteError`. `--ignore-minor` adds exiftool `-m` to push writes through minor errors.
- **Negative coordinates must use the `--gps=LAT,LON` form** (with `=`); `--gps -33.4,-70.6` fails because argparse reads the leading `-` as a flag.
- `AllDates` only touches the three EXIF date tags — it does **not** write `XMP:DateCreated`, `GPSDateStamp`, etc.
- `rauli.ombu/` is **user data** (downloaded, EXIF-stripped Instagram images used during this project), not part of the tool — don't treat it as source.
