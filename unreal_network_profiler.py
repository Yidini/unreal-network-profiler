"""Compare two Unreal Engine CSV Profiler captures using only the Python standard library."""
import argparse
import csv
import json
import math
import sys
from pathlib import Path


# Key, profiler column, aggregation, output unit. The net driver's rates
# are sampled gauges, whereas the per-frame packet counters are increments.
METRICS = {
    "in_bytes_s": ("Replication/InRate", "rate", "B/s"),
    "out_bytes_s": ("Replication/OutRate", "rate", "B/s"),
    "in_packets_s": ("Replication/InPacketsPerFrame", "count", "packets/s"),
    "out_packets_s": ("Replication/OutPacketsPerFrame", "count", "packets/s"),
    "replication_p95_ms": ("Replication/ServerReplicateActorTimeMS", "p95", "ms"),
    "frame_p95_ms": ("FrameTime", "p95", "ms"),
}


class InputError(ValueError):
    """An error safe to display without exposing capture contents."""


def rows(stream):
    """Discard the final metadata record, which can include a command line."""
    stream.seek(0)
    reader = csv.reader(stream, strict=True)
    for row in reader:
        if not row:
            continue
        if row[0].casefold() == "[hasheaderrowatend]":
            if len(row) < 2 or row[1] != "1" or any(line.strip() for line in stream):
                raise InputError("invalid or misplaced metadata record")
            break
        yield reader.line_num, row


def header(stream):
    """Unreal can append columns while capturing. The last header is authoritative."""
    records = rows(stream)
    first = next(records, None)
    if not first:
        raise InputError("empty capture")
    names = first[1]
    final = False
    for line, row in records:
        if final:
            raise InputError(f"line {line}: unexpected data following the final header")
        if row == names or (row[0] == "EVENTS" and "FrameTime" in row):
            if row[:len(names)] != names:
                raise InputError(f"line {line}: conflicting final header")
            names, final = row, True
    if "FrameTime" not in names:
        raise InputError("missing FrameTime column")
    for column, _, _ in METRICS.values():
        if names.count(column) > 1:
            raise InputError(f"ambiguous column {column}")
    return names


def number(row, index, name, line):
    if index >= len(row) or not row[index].strip():
        raise InputError(f"line {line}: missing {name}")
    try:
        value = float(row[index])
    except ValueError:
        raise InputError(f"line {line}: invalid {name}") from None
    if not math.isfinite(value) or value < 0 or (name == "FrameTime" and value == 0):
        raise InputError(f"line {line}: invalid {name}")
    return value


def summarize(stream, skip, frames):
    names = header(stream)
    selected = {key: names.index(col) for key, (col, _, _) in METRICS.items() if col in names}
    if len(selected) == 1:
        raise InputError("no supported Replication columns")
    samples = {key: [] for key in selected}
    records = rows(stream)
    next(records)
    for n, (line, row) in enumerate(records):
        if row == names or (frames is not None and n >= skip + frames):
            break
        if n < skip:
            continue
        if len(row) > len(names):
            raise InputError(f"line {line}: more cells than the final header")
        for key, index in selected.items():
            col, kind, _ = METRICS[key]
            value = number(row, index, col, line)
            if kind == "count" and not value.is_integer():
                raise InputError(f"line {line}: expected whole packet count for {col}")
            samples[key].append(value)
    times = samples["frame_p95_ms"]
    if not times or (frames is not None and len(times) != frames):
        raise InputError("not enough frames for the requested window")
    duration_ms = math.fsum(times)
    if duration_ms / 1000 == 0:
        raise InputError("duration too short")
    values = {}
    for key, data in samples.items():
        kind = METRICS[key][1]
        if kind == "rate":
            result = math.fsum(t * x for t, x in zip(times, data)) / duration_ms
        elif kind == "count":
            result = math.fsum(data) / (duration_ms / 1000)
        else:
            result = sorted(data)[math.ceil(0.95 * len(data)) - 1]
        if not math.isfinite(result):
            raise InputError(f"numeric overflow in {key}")
        values[key] = result
    return {"frames": len(times), "seconds": duration_ms / 1000}, values


def read_capture(path, label, skip, frames):
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            return summarize(stream, skip, frames)
    except InputError as exc:
        raise InputError(f"{label}: {exc}") from None
    except OSError as exc:
        raise InputError(f"{label}: cannot read file ({exc.strerror})") from None
    except (UnicodeError, csv.Error):
        raise InputError(f"{label}: malformed CSV or invalid UTF-8") from None
    except OverflowError:
        raise InputError(f"{label}: numeric overflow") from None


def parse_limits(items):
    limits = {}
    for item in items:
        key, _, raw = item.partition("=")
        try:
            value = float(raw)
        except ValueError:
            raise InputError("expected --limit METRIC=PERCENT") from None
        if key not in METRICS or key in limits or not math.isfinite(value) or value < 0:
            raise InputError("limits must use unique supported keys and finite nonnegative percentages")
        limits[key] = value
    return limits


def compare(args):
    if args.skip < 0 or (args.frames is not None and args.frames < 1):
        raise InputError("--skip must be nonnegative and --frames must be positive")
    limits = parse_limits(args.limit)
    baseline, left = read_capture(args.baseline, "baseline", args.skip, args.frames)
    candidate, right = read_capture(args.candidate, "candidate", args.skip, args.frames)
    if left.keys() != right.keys():
        raise InputError("metrics differ between captures: " + ", ".join(sorted(left.keys() ^ right.keys())))
    missing = limits.keys() - left.keys()
    if missing:
        raise InputError("missing required metrics: " + ", ".join(sorted(missing)))
    metrics = {}
    status = "pass" if limits else "compared"
    for key, before in left.items():
        after = right[key]
        change = (after - before) / before * 100 if before else None
        if change is not None and not math.isfinite(change):
            raise InputError(f"percentage overflow in {key}")
        limit = limits.get(key)
        failed = False
        if limit is not None:
            failed = after > 0 if not before else change > limit and not math.isclose(
                change, limit, rel_tol=1e-12
            )
            if failed:
                status = "regression"
        metrics[key] = {
            "unit": METRICS[key][2], "baseline": before, "candidate": after,
            "change_pct": change, "limit_pct": limit, "regression": failed,
        }
    return {"schema_version": 1, "status": status, "baseline": baseline,
            "candidate": candidate, "metrics": metrics}


def display(report):
    for name in ("baseline", "candidate"):
        run = report[name]
        print(f"{name:<10} {run['frames']} frames in {run['seconds']:.3f} s")
    print(f"\n{'metric':<23}{'unit':<12}{'baseline':>12}{'candidate':>12}{'change':>11}  limit")
    for key, row in report["metrics"].items():
        pct = row["change_pct"]
        delta = "n/a" if pct is None else f"{pct:+.2f}%"
        limit = "-" if row["limit_pct"] is None else f"+{row['limit_pct']:g}%"
        flag = " FAIL" if row["regression"] else ""
        print(f"{key:<23}{row['unit']:<12}{row['baseline']:>12.2f}{row['candidate']:>12.2f}"
              f"{delta:>11}  {limit}{flag}")
    print("\n" + report["status"].upper())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--skip", type=int, default=0, help="skip N warm-up frames in each capture")
    parser.add_argument("--frames", type=int, help="require exactly N frames per window after skipping")
    parser.add_argument("--limit", action="append", default=[], metavar="METRIC=PERCENT",
                        help="maximum allowed increase, repeatable. Keys: " + ", ".join(METRICS))
    parser.add_argument("--json", action="store_true", help="print a single JSON object")
    args = parser.parse_args(argv)
    try:
        report = compare(args)
    except InputError as exc:
        if args.json:
            print(json.dumps({"schema_version": 1, "status": "error", "error": str(exc)}, sort_keys=True))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        display(report)
    return int(report["status"] == "regression")


if __name__ == "__main__":
    raise SystemExit(main())
