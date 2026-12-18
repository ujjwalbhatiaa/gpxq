"""gpxq — analyse GPX tracks from the command line.

Parses GPX 1.0/1.1 files (tracks, segments, track points, optional
elevation and timestamps) and reports distance, elevation gain/loss,
moving time, average pace/speed, and per-kilometre splits. Pure
standard library; no dependencies.

Usage:
    python3 gpxq.py run.gpx
    python3 gpxq.py run.gpx --splits 1000 --json
    cat run.gpx | python3 gpxq.py -
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone

EARTH_RADIUS_M = 6_371_008.8  # IUGG mean Earth radius


@dataclass
class Point:
    lat: float
    lon: float
    ele: float | None = None
    time: datetime | None = None


@dataclass
class Segment:
    points: list[Point]


def _local(tag: str) -> str:
    """Strip the XML namespace from a tag name."""
    return tag.rsplit("}", 1)[-1]


def _parse_time(text: str) -> datetime | None:
    text = text.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def parse_gpx(xml_text: str) -> list[Segment]:
    """Parse GPX text into a list of segments (one per <trkseg>).

    Route points (<rtept>) are treated as a single segment when a file
    has no tracks, so route exports still analyse cleanly.
    """
    root = ET.fromstring(xml_text)
    segments: list[Segment] = []
    route_points: list[Point] = []

    for elem in root.iter():
        name = _local(elem.tag)
        if name == "trkseg":
            points = [_parse_point(child) for child in elem if _local(child.tag) == "trkpt"]
            points = [p for p in points if p is not None]
            if points:
                segments.append(Segment(points))
        elif name == "rtept":
            point = _parse_point(elem)
            if point is not None:
                route_points.append(point)

    if not segments and route_points:
        segments.append(Segment(route_points))
    return segments


def _parse_point(elem: ET.Element) -> Point | None:
    try:
        lat = float(elem.get("lat", ""))
        lon = float(elem.get("lon", ""))
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    ele: float | None = None
    when: datetime | None = None
    for child in elem:
        name = _local(child.tag)
        if name == "ele" and child.text:
            try:
                ele = float(child.text.strip())
            except ValueError:
                ele = None
        elif name == "time" and child.text:
            when = _parse_time(child.text)
    return Point(lat=lat, lon=lon, ele=ele, time=when)


def haversine_m(a: Point, b: Point) -> float:
    """Great-circle distance between two points, in metres."""
    phi1, phi2 = math.radians(a.lat), math.radians(b.lat)
    dphi = math.radians(b.lat - a.lat)
    dlambda = math.radians(b.lon - a.lon)
    h = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def _elevation_totals(points: list[Point], threshold_m: float) -> tuple[float, float]:
    """Elevation gain/loss with a noise threshold.

    Consumer GPS elevation jitters by a metre or two between samples;
    only count a change once it accumulates past ``threshold_m`` from
    the last accepted reference elevation.
    """
    gain = loss = 0.0
    reference: float | None = None
    for point in points:
        if point.ele is None:
            continue
        if reference is None:
            reference = point.ele
            continue
        delta = point.ele - reference
        if delta >= threshold_m:
            gain += delta
            reference = point.ele
        elif delta <= -threshold_m:
            loss += -delta
            reference = point.ele
    return gain, loss


def analyse(segments: list[Segment], split_m: float = 1000.0,
            ele_threshold_m: float = 3.0) -> dict:
    """Compute summary statistics and splits for parsed segments.

    Distance and time never accumulate across segment boundaries (a
    paused recording should not invent distance or moving time).
    """
    total_distance = 0.0
    gain = loss = 0.0
    elapsed_s: float | None = None
    moving_s = 0.0
    have_times = False
    max_ele: float | None = None
    min_ele: float | None = None
    point_count = 0

    # Split bookkeeping: (distance_m, seconds_or_None) at each boundary.
    splits: list[dict] = []
    split_start_dist = 0.0
    split_start_time: datetime | None = None
    next_boundary = split_m
    cumulative_dist = 0.0
    last_time: datetime | None = None

    for segment in segments:
        points = segment.points
        point_count += len(points)
        seg_gain, seg_loss = _elevation_totals(points, ele_threshold_m)
        gain += seg_gain
        loss += seg_loss
        for point in points:
            if point.ele is not None:
                max_ele = point.ele if max_ele is None else max(max_ele, point.ele)
                min_ele = point.ele if min_ele is None else min(min_ele, point.ele)
        if split_start_time is None and points and points[0].time is not None:
            split_start_time = points[0].time

        for prev, cur in zip(points, points[1:]):
            step = haversine_m(prev, cur)
            total_distance += step
            if prev.time is not None and cur.time is not None:
                have_times = True
                dt = (cur.time - prev.time).total_seconds()
                if dt > 0:
                    # Count as moving unless essentially stationary.
                    if step / dt >= 0.3:  # >= ~1 km/h
                        moving_s += dt
                    last_time = cur.time
            # Emit any split boundaries crossed by this step, linearly
            # interpolating the crossing time inside the step.
            while split_m > 0 and cumulative_dist + step >= next_boundary:
                fraction = 0.0 if step == 0 else (next_boundary - cumulative_dist) / step
                boundary_time: datetime | None = None
                if prev.time is not None and cur.time is not None:
                    span = (cur.time - prev.time).total_seconds()
                    boundary_time = prev.time.fromtimestamp(
                        prev.time.timestamp() + fraction * span, tz=timezone.utc)
                seconds = None
                if boundary_time is not None and split_start_time is not None:
                    seconds = (boundary_time - split_start_time).total_seconds()
                splits.append({
                    "split": len(splits) + 1,
                    "distance_m": round(next_boundary - split_start_dist, 1),
                    "seconds": round(seconds, 1) if seconds is not None else None,
                    "pace_s_per_km": (
                        round(seconds / ((next_boundary - split_start_dist) / 1000.0), 1)
                        if seconds is not None and next_boundary > split_start_dist else None
                    ),
                })
                split_start_dist = next_boundary
                split_start_time = boundary_time
                next_boundary += split_m
            cumulative_dist += step

    first_time = next((p.time for s in segments for p in s.points if p.time), None)
    last_seen = None
    for segment in segments:
        for point in segment.points:
            if point.time is not None:
                last_seen = point.time
    if first_time is not None and last_seen is not None and last_seen > first_time:
        elapsed_s = (last_seen - first_time).total_seconds()

    # Trailing partial split.
    remainder = total_distance - split_start_dist
    if split_m > 0 and remainder > 1.0:
        seconds = None
        if split_start_time is not None and last_seen is not None:
            seconds = (last_seen - split_start_time).total_seconds()
        splits.append({
            "split": len(splits) + 1,
            "distance_m": round(remainder, 1),
            "seconds": round(seconds, 1) if seconds is not None else None,
            "pace_s_per_km": (
                round(seconds / (remainder / 1000.0), 1)
                if seconds is not None and remainder > 0 else None
            ),
            "partial": True,
        })

    avg_speed_kmh = None
    avg_pace_s_per_km = None
    if moving_s > 0 and total_distance > 0:
        avg_speed_kmh = round(total_distance / moving_s * 3.6, 2)
        avg_pace_s_per_km = round(moving_s / (total_distance / 1000.0), 1)

    return {
        "segments": len(segments),
        "points": point_count,
        "distance_m": round(total_distance, 1),
        "distance_km": round(total_distance / 1000.0, 3),
        "elevation_gain_m": round(gain, 1),
        "elevation_loss_m": round(loss, 1),
        "min_elevation_m": min_ele,
        "max_elevation_m": max_ele,
        "elapsed_s": round(elapsed_s, 1) if elapsed_s is not None else None,
        "moving_s": round(moving_s, 1) if have_times else None,
        "avg_speed_kmh": avg_speed_kmh,
        "avg_pace_s_per_km": avg_pace_s_per_km,
        "splits": splits,
    }


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(round(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _fmt_pace(s_per_km: float | None) -> str:
    if s_per_km is None:
        return "—"
    minutes, secs = divmod(int(round(s_per_km)), 60)
    return f"{minutes}:{secs:02d} /km"


def format_report(stats: dict) -> str:
    lines = [
        f"Distance:      {stats['distance_km']:.2f} km "
        f"({stats['points']} points, {stats['segments']} segment(s))",
        f"Elevation:     +{stats['elevation_gain_m']:.0f} m / "
        f"-{stats['elevation_loss_m']:.0f} m"
        + (f"  (min {stats['min_elevation_m']:.0f} m, max {stats['max_elevation_m']:.0f} m)"
           if stats["min_elevation_m"] is not None else ""),
        f"Elapsed time:  {_fmt_duration(stats['elapsed_s'])}",
        f"Moving time:   {_fmt_duration(stats['moving_s'])}",
    ]
    if stats["avg_speed_kmh"] is not None:
        lines.append(
            f"Average speed: {stats['avg_speed_kmh']:.1f} km/h  "
            f"(pace {_fmt_pace(stats['avg_pace_s_per_km'])})")
    if stats["splits"]:
        lines.append("")
        lines.append("Splits:")
        for split in stats["splits"]:
            label = f"  {split['split']:>2}. {split['distance_m'] / 1000.0:.2f} km"
            if split.get("partial"):
                label += " (partial)"
            lines.append(
                f"{label:<22} {_fmt_duration(split['seconds']):>8}   "
                f"{_fmt_pace(split['pace_s_per_km'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gpxq", description="Analyse a GPX track: distance, elevation, pace, splits.")
    parser.add_argument("file", help="GPX file to analyse, or - for stdin")
    parser.add_argument("--splits", type=float, default=1000.0, metavar="METRES",
                        help="split length in metres (default 1000; 0 disables splits)")
    parser.add_argument("--ele-threshold", type=float, default=3.0, metavar="METRES",
                        help="elevation noise threshold in metres (default 3)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    args = parser.parse_args(argv)

    try:
        if args.file == "-":
            xml_text = sys.stdin.read()
        else:
            with open(args.file, encoding="utf-8") as handle:
                xml_text = handle.read()
    except OSError as exc:
        print(f"gpxq: cannot read {args.file}: {exc.strerror or exc}", file=sys.stderr)
        return 2

    try:
        segments = parse_gpx(xml_text)
    except ET.ParseError as exc:
        print(f"gpxq: not valid XML/GPX: {exc}", file=sys.stderr)
        return 2
    if not segments:
        print("gpxq: no track or route points found", file=sys.stderr)
        return 1

    stats = analyse(segments, split_m=args.splits, ele_threshold_m=args.ele_threshold)
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(format_report(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
