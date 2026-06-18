#!/usr/bin/env python3
"""Get and set image metadata (date taken + location) across jpg/png/heic/raw.

Uses ExifTool (via the PyExifTool wrapper) so it can read AND write metadata for
the full range of camera/phone formats, including HEIC and RAW which pure-Python
libraries cannot write.

Two subcommands:

    get  SOURCE                 read and print the relevant metadata
    set  SOURCE [options]       write date taken and/or location

The `set` command is DRY-RUN by default. Pass --apply to actually modify files.
Editing is done in place (no _original backups are left).

See README.md for installation and full usage.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

try:
    import exiftool
    from exiftool.exceptions import ExifToolExecuteError
except ImportError:  # pragma: no cover - import guard
    sys.exit(
        "PyExifTool is not installed. Run:\n"
        "    pip install -r requirements.txt\n"
        "(and make sure the `exiftool` binary is installed too)."
    )

# ============================================================================
# CONFIG  --  edit these defaults, or override any of them on the command line.
# ============================================================================
SOURCE_FOLDER = ""            # path to scan (recurses into subfolders)
DATE_TAKEN = None             # "YYYY-MM-DD" constant date, or None
DATE_FROM_FOLDER = False      # True -> parse each image's parent folder name
TIME_TAKEN = "12:00:00"       # time component for the date (noon default; see below)
FOLDER_ID_TZ = "America/Santiago"  # tz used by --datetime-from-folder-id (see below)

MAPS_URL = ""                 # Google Maps share URL -> coords + reverse-geocoded place
GPS_LATITUDE = None           # decimal degrees, e.g. -33.4489 ; None to skip GPS
GPS_LONGITUDE = None          # decimal degrees, e.g. -70.6693
LOC_CITY = ""
LOC_STATE = ""
LOC_COUNTRY = ""
LOC_SUBLOCATION = ""
# ============================================================================

# Note on the noon default: DateTimeOriginal is naive local time. A viewer that
# applies a negative UTC offset to 00:00:00 can roll the date back a day, so we
# default the time to 12:00:00.

DEFAULT_EXTS = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp",
    ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2", ".dng", ".pef", ".srw",
}

# Nominatim requires a descriptive User-Agent and asks for <= 1 request/second.
# We make exactly one geocoding request per run, well within that policy.
USER_AGENT = "image-metadata-script/1.0 (personal photo tagging)"

FOLDER_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
FOLDER_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_(.+)")

# Instagram media IDs encode the post's creation time in their high bits, and the
# shortcode (first 11 chars of the id) is base64 of that id. Used by the
# --datetime-from-folder-id mode for folders named "YYYY-MM-DD_<shortcode...>".
IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
IG_EPOCH_MS = 1314220021721  # Instagram custom epoch (milliseconds)


@dataclass
class Location:
    """A single location applied to every image in a run."""

    lat: float | None = None
    lon: float | None = None
    city: str = ""
    state: str = ""
    country: str = ""
    sublocation: str = ""

    def has_gps(self) -> bool:
        return self.lat is not None and self.lon is not None

    def has_text(self) -> bool:
        return any([self.city, self.state, self.country, self.sublocation])

    def is_empty(self) -> bool:
        return not self.has_gps() and not self.has_text()


# ---------------------------------------------------------------------------
# Google Maps URL -> coordinates + place
# ---------------------------------------------------------------------------
def expand_short_url(url: str) -> str:
    """Follow redirects so a maps.app.goo.gl / goo.gl/maps short link becomes the
    full maps URL that contains coordinates."""
    if not re.search(r"(maps\.app\.goo\.gl|goo\.gl/maps)", url):
        return url
    try:
        resp = requests.get(
            url, allow_redirects=True, timeout=20, headers={"User-Agent": USER_AGENT}
        )
        return resp.url
    except requests.RequestException as exc:
        print(f"  ! could not expand short link ({exc}); using URL as-is", file=sys.stderr)
        return url


def parse_coords(url: str) -> tuple[float, float] | None:
    """Extract (lat, lon) from a Google Maps URL, trying the most precise form first."""
    # 1. !3d<lat>!4d<lon>  -> the place's precise coordinates (in the data= blob)
    m = re.search(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", url)
    if m:
        return float(m.group(1)), float(m.group(2))
    # 2. @<lat>,<lon>  -> the map viewport center
    m = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", url)
    if m:
        return float(m.group(1)), float(m.group(2))
    # 3. query parameters: q / ll / query / center / destination
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    for key in ("q", "ll", "query", "center", "destination", "daddr"):
        for val in qs.get(key, []):
            m = re.match(r"\s*(-?\d+\.\d+),\s*(-?\d+\.\d+)", val)
            if m:
                return float(m.group(1)), float(m.group(2))
    return None


def parse_place_name(url: str) -> str:
    """Best-effort place name from the /maps/place/<NAME>/ path segment."""
    m = re.search(r"/maps/place/([^/@]+)", url)
    return urllib.parse.unquote_plus(m.group(1)).strip() if m else ""


def reverse_geocode(lat: float, lon: float) -> dict:
    """Reverse-geocode coordinates to a structured address via Nominatim (OSM)."""
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={
                "format": "jsonv2", "lat": lat, "lon": lon,
                "zoom": 18, "addressdetails": 1,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json().get("address", {})
    except (requests.RequestException, ValueError) as exc:
        print(f"  ! reverse geocoding failed ({exc}); place fields left empty", file=sys.stderr)
        return {}


def resolve_maps_url(url: str) -> Location:
    """Turn a Google Maps share URL into a Location (coords + city/state/country/place)."""
    full = expand_short_url(url.strip())
    coords = parse_coords(full)
    if coords is None:
        print(f"  ! could not find coordinates in the Maps URL:\n    {full}", file=sys.stderr)
        return Location()

    lat, lon = coords
    loc = Location(lat=lat, lon=lon, sublocation=parse_place_name(full))
    addr = reverse_geocode(lat, lon)
    if addr:
        loc.city = (
            addr.get("city") or addr.get("town") or addr.get("village")
            or addr.get("municipality") or addr.get("county") or ""
        )
        loc.state = addr.get("state", "")
        loc.country = addr.get("country", "")
        if not loc.sublocation:
            loc.sublocation = addr.get("suburb") or addr.get("neighbourhood") or ""
    return loc


def resolve_location(args) -> Location:
    """Build the run's Location: seed from the Maps URL (if any), then let explicit
    CLI flags / config constants override individual fields."""
    maps_url = args.maps_url or MAPS_URL
    loc = resolve_maps_url(maps_url) if maps_url else Location()

    # Explicit GPS wins over whatever the URL produced.
    gps = args.gps
    if gps:
        try:
            lat_s, lon_s = gps.split(",")
            loc.lat, loc.lon = float(lat_s), float(lon_s)
        except ValueError:
            sys.exit(f"--gps must be 'LAT,LON' (got: {gps!r})")
    elif GPS_LATITUDE is not None and GPS_LONGITUDE is not None and not maps_url:
        loc.lat, loc.lon = float(GPS_LATITUDE), float(GPS_LONGITUDE)

    # Explicit text fields override seeded ones; config constants fill the rest.
    loc.city = args.city or loc.city or LOC_CITY
    loc.state = args.state or loc.state or LOC_STATE
    loc.country = args.country or loc.country or LOC_COUNTRY
    loc.sublocation = args.sublocation or loc.sublocation or LOC_SUBLOCATION
    return loc


# ---------------------------------------------------------------------------
# Files and dates
# ---------------------------------------------------------------------------
def parse_exts(raw: str | None) -> set[str]:
    if not raw:
        return DEFAULT_EXTS
    out = set()
    for part in raw.split(","):
        part = part.strip().lower().lstrip(".")
        if part:
            out.add("." + part)
    return out


def find_images(source: Path, exts: set[str]) -> list[Path]:
    files = [
        p for p in sorted(source.rglob("*"))
        if p.is_file() and p.suffix.lower() in exts and not p.name.endswith("_original")
    ]
    return files


def folder_id_datetime(folder_name: str, tzname: str) -> tuple[str | None, str | None, str | None]:
    """Decode the Instagram shortcode after a folder's date prefix into the post's
    creation time, expressed in tzname. Returns (exif_datetime, offset, warning)."""
    m = FOLDER_ID_RE.match(folder_name)
    if not m:
        return None, None, f"no id in folder '{folder_name}', datetime skipped"
    code = m.group(1)[:11]
    try:
        media_id = 0
        for ch in code:
            media_id = media_id * 64 + IG_ALPHABET.index(ch)
        ms = (media_id >> 23) + IG_EPOCH_MS
        local = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(ZoneInfo(tzname))
    except (ValueError, KeyError, OSError) as exc:
        return None, None, f"could not decode id in '{folder_name}' ({exc})"
    off = local.strftime("%z")  # e.g. -0300 -> -03:00
    return local.strftime("%Y:%m:%d %H:%M:%S"), f"{off[:3]}:{off[3:]}", None


def date_for_file(path: Path, mode: str, const_date: str | None, time_str: str,
                  tzname: str) -> tuple[str | None, str | None, str | None]:
    """Return (exif_datetime, offset, warning). exif_datetime is 'YYYY:MM:DD HH:MM:SS'
    or None; offset is an EXIF time-zone string (e.g. '-04:00') or None."""
    if mode == "folder_id":
        return folder_id_datetime(path.parent.name, tzname)
    if mode == "constant":
        day = const_date
    elif mode == "folder":
        m = FOLDER_DATE_RE.match(path.parent.name)
        if not m:
            return None, None, f"no date prefix in folder '{path.parent.name}', date skipped"
        day = m.group(1)
    else:
        return None, None, None

    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return None, None, f"invalid date '{day}', date skipped"
    return f"{day.replace('-', ':')} {time_str}", None, None


# ---------------------------------------------------------------------------
# Tag building
# ---------------------------------------------------------------------------
def build_tags(exif_datetime: str | None, loc: Location, offset: str | None = None) -> dict:
    tags: dict = {}
    if exif_datetime:
        # Shortcut that writes DateTimeOriginal + CreateDate + ModifyDate at once.
        tags["AllDates"] = exif_datetime
        if offset:
            # Record the UTC offset so the (naive) local time is unambiguous.
            tags["OffsetTimeOriginal"] = offset
            tags["OffsetTimeDigitized"] = offset
            tags["OffsetTime"] = offset
    if loc.has_gps():
        tags["GPSLatitude"] = abs(loc.lat)
        tags["GPSLatitudeRef"] = "N" if loc.lat >= 0 else "S"
        tags["GPSLongitude"] = abs(loc.lon)
        tags["GPSLongitudeRef"] = "E" if loc.lon >= 0 else "W"
    # XMP group tags are portable across jpg/png/heic/raw.
    if loc.city:
        tags["XMP:City"] = loc.city
    if loc.state:
        tags["XMP:State"] = loc.state
    if loc.country:
        tags["XMP:Country"] = loc.country
    if loc.sublocation:
        tags["XMP:Location"] = loc.sublocation
    return tags


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
GET_TAGS = [
    "EXIF:DateTimeOriginal", "EXIF:CreateDate", "EXIF:ModifyDate",
    "Composite:GPSLatitude", "Composite:GPSLongitude",
    "XMP:City", "IPTC:City",
    "XMP:State", "IPTC:Province-State",
    "XMP:Country", "IPTC:Country-PrimaryLocationName",
    "XMP:Location", "IPTC:Sub-location",
]


def find_value(meta: dict, *suffixes: str):
    """Look up a value in an exiftool result dict by tag-name suffix (group-agnostic)."""
    for suffix in suffixes:
        for key, val in meta.items():
            if key.split(":")[-1].lower() == suffix.lower():
                return val
    return None


def cmd_get(args) -> int:
    source = Path(args.source).expanduser()
    if not source.exists():
        sys.exit(f"Source not found: {source}")
    files = find_images(source, parse_exts(args.ext))
    if not files:
        print("No matching images found.")
        return 0

    with exiftool.ExifToolHelper() as et:
        results = et.get_tags([str(f) for f in files], tags=GET_TAGS)

    if args.json:
        import json
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return 0

    print(f"{len(files)} image(s) under {source}\n")
    for meta in results:
        path = meta.get("SourceFile", "?")
        date = find_value(meta, "DateTimeOriginal") or "-"
        lat = find_value(meta, "GPSLatitude")
        lon = find_value(meta, "GPSLongitude")
        gps = f"{lat}, {lon}" if lat is not None and lon is not None else "-"
        city = find_value(meta, "City") or "-"
        country = find_value(meta, "Country", "Country-PrimaryLocationName") or "-"
        print(f"  {path}")
        print(f"      date : {date}")
        print(f"      gps  : {gps}")
        print(f"      place: {city} / {country}")
    return 0


def cmd_set(args) -> int:
    source = Path(args.source).expanduser()
    if not source.exists():
        sys.exit(f"Source not found: {source}")

    # Resolve the date mode (CLI overrides config; the date options are exclusive).
    if args.datetime_from_folder_id:
        date_mode, const_date = "folder_id", None
    elif args.date_from_folder:
        date_mode, const_date = "folder", None
    elif args.date:
        date_mode, const_date = "constant", args.date
    elif DATE_FROM_FOLDER:
        date_mode, const_date = "folder", None
    elif DATE_TAKEN:
        date_mode, const_date = "constant", DATE_TAKEN
    else:
        date_mode, const_date = "none", None

    if date_mode == "constant":
        try:
            datetime.strptime(const_date, "%Y-%m-%d")
        except (ValueError, TypeError):
            sys.exit(f"--date must be YYYY-MM-DD (got: {const_date!r})")

    loc = resolve_location(args)

    if date_mode == "none" and loc.is_empty():
        sys.exit(
            "Nothing to do: provide a date (--date / --date-from-folder) and/or a "
            "location (--maps-url / --gps / --city ...)."
        )

    files = find_images(source, parse_exts(args.ext))
    if not files:
        print("No matching images found.")
        return 0

    # Echo resolved settings.
    print("Resolved settings:")
    print(f"  source     : {source}  ({len(files)} image(s))")
    print(f"  date mode  : {date_mode}" + (f"  ({const_date})" if const_date else ""))
    if date_mode == "folder_id":
        print(f"  time       : decoded from folder id, tz {args.id_tz}")
    else:
        print(f"  time       : {args.time}")
    if loc.has_gps():
        print(f"  gps        : {loc.lat}, {loc.lon}")
    if loc.has_text():
        print(f"  place      : {loc.city} / {loc.state} / {loc.country}"
              + (f" / {loc.sublocation}" if loc.sublocation else ""))
    if not args.apply:
        print("\n*** DRY RUN — no files will be modified. Re-run with --apply to write. ***")
    print()

    # exiftool reports the real outcome on stdout ("N image files updated" /
    # "Nothing to do"); PyExifTool does not reliably surface stderr warnings in
    # stay_open mode, so we key off stdout and the raised error for failures.
    write_params = ["-overwrite_original", "-P"]
    if args.ignore_minor:
        write_params.append("-m")  # let minor errors/warnings through instead of failing

    ok = unchanged = failed = skipped_date = 0
    with exiftool.ExifToolHelper() as et:
        for path in files:
            exif_dt, offset, warn = date_for_file(path, date_mode, const_date, args.time, args.id_tz)
            if warn:
                print(f"  ! {path}: {warn}")
                skipped_date += 1
            tags = build_tags(exif_dt, loc, offset)
            if not tags:
                continue

            if not args.apply:
                changes = ", ".join(f"{k}={v}" for k, v in tags.items())
                print(f"  [dry] {path}\n        {changes}")
                ok += 1
                continue

            try:
                out = (et.set_tags([str(path)], tags=tags, params=write_params) or "").strip()
                low = out.lower()
                if "0 image files updated" in low or "nothing to do" in low or "weren't updated" in low:
                    print(f"  ~ {path}: not updated — {out or 'no change written'}"
                          " (try --ignore-minor)")
                    unchanged += 1
                else:
                    print(f"  ✓ {path}")
                    ok += 1
            except ExifToolExecuteError as exc:
                msg = (exc.stderr or exc.stdout or str(exc)).strip().replace("\n", " ")
                print(f"  ✗ {path}: {msg} (try --ignore-minor)", file=sys.stderr)
                failed += 1

    print("\nSummary:")
    verb = "would update" if not args.apply else "updated"
    print(f"  {verb}: {ok}")
    if unchanged:
        print(f"  not updated (exiftool reported no change): {unchanged}")
    if failed:
        print(f"  failed: {failed}")
    if skipped_date:
        print(f"  date skipped (no folder date): {skipped_date}")
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Get/set image metadata (date taken + location) via ExifTool.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("get", help="read and print metadata")
    g.add_argument("source", nargs="?", default=SOURCE_FOLDER, help="folder to scan (recursive)")
    g.add_argument("--ext", help="comma-separated extensions to include (default: common image types)")
    g.add_argument("--json", action="store_true", help="dump raw metadata as JSON")
    g.set_defaults(func=cmd_get)

    s = sub.add_parser("set", help="write date taken and/or location")
    s.add_argument("source", nargs="?", default=SOURCE_FOLDER, help="folder to scan (recursive)")
    date_grp = s.add_mutually_exclusive_group()
    date_grp.add_argument("--date", help="constant date to set, format YYYY-MM-DD")
    date_grp.add_argument("--date-from-folder", action="store_true",
                          help="parse the leading YYYY-MM-DD from each image's parent folder name")
    date_grp.add_argument("--datetime-from-folder-id", action="store_true",
                          help="decode the Instagram shortcode after the date prefix in each "
                               "image's parent folder name into the post's full date+time")
    s.add_argument("--time", default=TIME_TAKEN, help="time component HH:MM:SS (default 12:00:00)")
    s.add_argument("--id-tz", default=FOLDER_ID_TZ,
                   help=f"timezone for --datetime-from-folder-id (default {FOLDER_ID_TZ})")
    s.add_argument("--maps-url", help="Google Maps share URL -> coords + reverse-geocoded place")
    s.add_argument("--gps", help="explicit coordinates LAT,LON (overrides --maps-url coords). "
                                 "For negative values use the = form: --gps=-33.45,-70.66")
    s.add_argument("--city")
    s.add_argument("--state")
    s.add_argument("--country")
    s.add_argument("--sublocation")
    s.add_argument("--ext", help="comma-separated extensions to include")
    s.add_argument("--ignore-minor", action="store_true",
                   help="pass exiftool -m to push writes through minor errors/warnings "
                        "(some RAW/HEIC files need this), instead of reporting them as failed")
    s.add_argument("--apply", action="store_true",
                   help="actually modify files (without it, the run is a dry run)")
    s.set_defaults(func=cmd_set)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not args.source:
        sys.exit("No source folder given (set SOURCE_FOLDER or pass it on the command line).")
    try:
        return args.func(args)
    except FileNotFoundError:
        sys.exit(
            "Could not run exiftool. Install the binary, e.g.:\n"
            "    sudo apt-get install libimage-exiftool-perl   # Debian/Ubuntu\n"
            "    brew install exiftool                          # macOS\n"
            "or download it from https://exiftool.org"
        )


if __name__ == "__main__":
    sys.exit(main())
