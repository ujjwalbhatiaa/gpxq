# gpxq

Analyse GPX tracks from the command line — distance, elevation gain/loss,
elapsed vs. moving time, average pace, and per-kilometre splits.
Pure Python standard library, no dependencies. Works with GPX exports
from Strava, Garmin, Apple Watch, and most GPS apps (GPX 1.0/1.1,
tracks or routes).

## Usage

```bash
python3 gpxq.py run.gpx
python3 gpxq.py ride.gpx --splits 5000        # 5 km splits
python3 gpxq.py hike.gpx --ele-threshold 5    # noisier GPS elevation
python3 gpxq.py run.gpx --json                # machine-readable output
cat run.gpx | python3 gpxq.py -               # read from stdin
```

Example output:

```
Distance:      10.02 km (1843 points, 1 segment(s))
Elevation:     +84 m / -79 m  (min 612 m, max 668 m)
Elapsed time:  52:10
Moving time:   50:41
Average speed: 11.9 km/h  (pace 5:03 /km)

Splits:
   1. 1.00 km           5:12   5:12 /km
   2. 1.00 km           5:01   5:01 /km
   ...
```

## How it works

- **Distance** — haversine great-circle distance between consecutive
  track points, summed within segments only. A paused recording (new
  segment) never invents distance across the gap.
- **Elevation** — gain/loss accumulate only once elevation moves past a
  noise threshold (default 3 m) from the last accepted reference, so
  consumer-GPS jitter doesn't inflate your climb.
- **Moving time** — intervals slower than ~1 km/h count as stopped, so
  traffic lights and photo breaks don't drag your pace.
- **Splits** — boundary crossing times are linearly interpolated inside
  the GPS step that crosses each split, with a trailing partial split.

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

MIT
