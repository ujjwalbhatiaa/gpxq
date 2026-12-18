"""Tests for gpxq. Run with: python3 -m unittest discover -s tests"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gpxq  # noqa: E402
from gpxq import Point, Segment, analyse, haversine_m, parse_gpx  # noqa: E402

# One degree of latitude is ~111.195 km with the mean Earth radius used.
DEG_LAT_M = math.pi / 180.0 * gpxq.EARTH_RADIUS_M


def gpx(points, namespace=True):
    ns = ' xmlns="http://www.topografix.com/GPX/1/1"' if namespace else ""
    body = ""
    for lat, lon, ele, time in points:
        body += f'<trkpt lat="{lat}" lon="{lon}">'
        if ele is not None:
            body += f"<ele>{ele}</ele>"
        if time is not None:
            body += f"<time>{time}</time>"
        body += "</trkpt>"
    return (f'<?xml version="1.0"?><gpx version="1.1"{ns}>'
            f"<trk><trkseg>{body}</trkseg></trk></gpx>")


class TestParse(unittest.TestCase):
    def test_namespaced_track(self):
        segments = parse_gpx(gpx([(53.5, -113.5, 650, "2026-12-18T15:00:00Z"),
                                  (53.501, -113.5, 652, "2026-12-18T15:01:00Z")]))
        self.assertEqual(len(segments), 1)
        self.assertEqual(len(segments[0].points), 2)
        self.assertEqual(segments[0].points[0].ele, 650.0)
        self.assertIsNotNone(segments[0].points[0].time)

    def test_no_namespace(self):
        segments = parse_gpx(gpx([(0, 0, None, None), (0.001, 0, None, None)],
                                 namespace=False))
        self.assertEqual(len(segments[0].points), 2)

    def test_route_fallback(self):
        xml = ('<gpx><rte><rtept lat="0" lon="0"/><rtept lat="0.01" lon="0"/>'
               "</rte></gpx>")
        segments = parse_gpx(xml)
        self.assertEqual(len(segments), 1)
        self.assertEqual(len(segments[0].points), 2)

    def test_invalid_coordinates_skipped(self):
        segments = parse_gpx(gpx([(91, 0, None, None), (0, 0, None, None),
                                  (0.001, 0, None, None)]))
        self.assertEqual(len(segments[0].points), 2)

    def test_empty(self):
        self.assertEqual(parse_gpx("<gpx></gpx>"), [])


class TestDistance(unittest.TestCase):
    def test_one_degree_latitude(self):
        d = haversine_m(Point(0, 0), Point(1, 0))
        self.assertAlmostEqual(d, DEG_LAT_M, delta=1.0)

    def test_same_point_zero(self):
        self.assertEqual(haversine_m(Point(53.5, -113.5), Point(53.5, -113.5)), 0.0)

    def test_segment_boundary_not_counted(self):
        # Two segments far apart: the jump between them adds no distance.
        seg_a = Segment([Point(0, 0), Point(0.001, 0)])
        seg_b = Segment([Point(1, 0), Point(1.001, 0)])
        stats = analyse([seg_a, seg_b], split_m=0)
        self.assertAlmostEqual(stats["distance_m"], 2 * 0.001 * DEG_LAT_M, delta=1.0)
        self.assertEqual(stats["segments"], 2)


class TestElevation(unittest.TestCase):
    def test_gain_loss_with_threshold(self):
        # Jitter of 1-2 m must not accumulate; real 10 m climbs must.
        eles = [100, 101, 100, 110, 111, 110, 100]
        points = [Point(i * 0.001, 0, ele=e) for i, e in enumerate(eles)]
        stats = analyse([Segment(points)], split_m=0, ele_threshold_m=3.0)
        self.assertEqual(stats["elevation_gain_m"], 10.0)
        self.assertEqual(stats["elevation_loss_m"], 10.0)
        self.assertEqual(stats["min_elevation_m"], 100.0)
        self.assertEqual(stats["max_elevation_m"], 111.0)

    def test_no_elevation(self):
        stats = analyse([Segment([Point(0, 0), Point(0.01, 0)])], split_m=0)
        self.assertEqual(stats["elevation_gain_m"], 0.0)
        self.assertIsNone(stats["max_elevation_m"])


class TestTimeAndSplits(unittest.TestCase):
    def _timed_track(self):
        # ~1.112 km per step (0.01 deg lat), 300 s per step -> 4.5 min/km.
        return parse_gpx(gpx([
            (0.00, 0, 100, "2026-12-18T15:00:00Z"),
            (0.01, 0, 100, "2026-12-18T15:05:00Z"),
            (0.02, 0, 100, "2026-12-18T15:10:00Z"),
            (0.03, 0, 100, "2026-12-18T15:15:00Z"),
        ]))

    def test_elapsed_moving_pace(self):
        stats = analyse(self._timed_track(), split_m=0)
        self.assertEqual(stats["elapsed_s"], 900.0)
        self.assertEqual(stats["moving_s"], 900.0)
        self.assertAlmostEqual(stats["distance_km"], 3.336, delta=0.01)
        self.assertAlmostEqual(stats["avg_pace_s_per_km"], 270.0, delta=2.0)

    def test_kilometre_splits(self):
        stats = analyse(self._timed_track(), split_m=1000.0)
        full = [s for s in stats["splits"] if not s.get("partial")]
        self.assertEqual(len(full), 3)
        for split in full:
            self.assertAlmostEqual(split["pace_s_per_km"], 270.0, delta=2.0)
        partial = stats["splits"][-1]
        self.assertTrue(partial.get("partial"))
        self.assertAlmostEqual(partial["distance_m"], 336.0, delta=5.0)

    def test_stationary_time_not_moving(self):
        segments = parse_gpx(gpx([
            (0, 0, None, "2026-12-18T15:00:00Z"),
            (0, 0, None, "2026-12-18T15:05:00Z"),      # 5 min standing still
            (0.01, 0, None, "2026-12-18T15:10:00Z"),   # then moving
        ]))
        stats = analyse(segments, split_m=0)
        self.assertEqual(stats["elapsed_s"], 600.0)
        self.assertEqual(stats["moving_s"], 300.0)

    def test_no_times(self):
        stats = analyse([Segment([Point(0, 0), Point(0.01, 0)])], split_m=1000.0)
        self.assertIsNone(stats["elapsed_s"])
        self.assertIsNone(stats["moving_s"])
        self.assertIsNone(stats["splits"][0]["seconds"])


class TestReport(unittest.TestCase):
    def test_format_report(self):
        stats = analyse(parse_gpx(gpx([
            (0, 0, 100, "2026-12-18T15:00:00Z"),
            (0.01, 0, 120, "2026-12-18T15:05:00Z"),
        ])))
        report = gpxq.format_report(stats)
        self.assertIn("Distance:", report)
        self.assertIn("Splits:", report)


if __name__ == "__main__":
    unittest.main()
