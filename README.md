# Unreal Network Profiler

Compare two Unreal Engine CSV Profiler captures from the command line. Track bandwidth, packet frequency and frame costs separately, then fail a CI job when a metric exceeds its budget. Python 3.10+ is the only requirement.

## Try it

Run from the repository root with the included synthetic captures.

```sh
python unreal_network_profiler.py examples/before.csv examples/after.csv --limit out_packets_s=10
```

```text
baseline   4 frames in 0.080 s
candidate  5 frames in 0.080 s

metric                 unit            baseline   candidate     change  limit
out_bytes_s            B/s             10000.00     9000.00    -10.00%  -
out_packets_s          packets/s          50.00       62.50    +25.00%  +10% FAIL
frame_p95_ms           ms                 20.00       16.00    -20.00%  -

REGRESSION
```

The candidate sent fewer bytes per second but 25% more packets per second. The command exits with **1** because the packet budget allowed only 10% growth. Both captures lasted 80 ms, even though they contain different numbers of frames.

## Collect comparable captures

1. Run a Development build with CSV profiling enabled. Start the process with `-csvCategories=Replication`. Use the same machine, build configuration, player count, route and network conditions for each capture. Compare client with client or server with server.
2. In the Unreal console, run `net.EnableNetStats 1` before measuring. Let the session settle for several seconds so the rate counters populate. Run `csvprofile start`, perform the scenario, then run `csvprofile stop`. Restore the previous network stats setting after capture.
3. Look in the project’s `Saved/Profiling/CSV/` directory. Verify that both files contain the desired columns and that the counters actually change under traffic. Capture metadata may include a command line. Keep raw files private.

## Input and units

Use uncompressed UTF-8 CSV with a header and one row per frame. An optional UTF-8 BOM, an `EVENTS` column, an expanded final header and Unreal’s trailing `[HasHeaderRowAtEnd],1,...` metadata record are supported. These column names follow the UE 5.8 CSV Profiler. Availability varies by build and net driver. Binary `.nprof` and `.utrace` files are unsupported.

| Metric key | Exact source column | Calculation |
| --- | --- | --- |
| `in_bytes_s` | `Replication/InRate` | Time-weighted mean in bytes/s |
| `out_bytes_s` | `Replication/OutRate` | Time-weighted mean in bytes/s |
| `in_packets_s` | `Replication/InPacketsPerFrame` | Total incoming packets / elapsed seconds |
| `out_packets_s` | `Replication/OutPacketsPerFrame` | Total outgoing packets / elapsed seconds |
| `replication_p95_ms` | `Replication/ServerReplicateActorTimeMS` | 95th percentile in ms |
| `frame_p95_ms` | `FrameTime` | 95th percentile in ms |

`FrameTime` must be positive and is measured in milliseconds. Both files must expose the same set of supported metrics, including at least one `Replication/` column. Order can differ. Unrelated columns are ignored. Blank, negative or nonfinite measurements and fractional packet counts are errors. If Unreal introduced a column mid-capture, skip early rows without it.

Elapsed time is the sum of frame times. Byte rates are sampled by the engine and may repeat across frames. The weighted mean estimates throughput, and cannot recover exact wire bytes. Percentiles use nearest rank across frames, including reported zeros. A zero-filled counter alone cannot establish that a system was idle.

## CI and automation

```sh
python unreal_network_profiler.py before.csv after.csv --skip 120 --frames 1800 --limit out_bytes_s=5 --limit frame_p95_ms=10 --json
```

* `--skip N` drops N warm-up frames from each input. `--frames N` requires N frames per file after that. By default all frames are used. A fixed frame count may cover different durations at different frame rates.
* Repeat `--limit key=percent` for each maximum allowed increase. Equality passes. Missing required metrics fail validation. From a baseline of zero, any positive value exceeds a percentage budget and the percentage change is undefined.
* Exit **0** for a comparison without limits or all limits met, **1** for a regression, **2** for usage or input errors.
* `--json` emits one object with `schema_version: 1`, `status` (`compared`, `pass`, `regression` or `error`), window summaries under `baseline` and `candidate`, and a `metrics` object keyed by the table above. Each metric includes `unit`, `baseline`, `candidate`, `change_pct`, `limit_pct` and `regression`. Undefined percentages and unset limits use `null`. Input errors have an `error` string instead of results. CLI syntax errors go to stderr.

Run the tests with `python -m unittest discover -s tests -v`. This independent project is available under the [MIT License](LICENSE).
