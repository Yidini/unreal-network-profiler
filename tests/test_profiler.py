import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import unreal_network_profiler as profiler


ROOT = Path(__file__).resolve().parents[1]
HEADER = "EVENTS,FrameTime,Replication/InRate,Replication/InPacketsPerFrame\n"
GOOD = HEADER + ",10,100,1\n,30,300,3\n"


class ComparisonTests(unittest.TestCase):
    def run_cli(self, before, after, *options, machine=True):
        with tempfile.TemporaryDirectory() as temp:
            paths = [Path(temp) / name for name in ("a.csv", "b.csv")]
            for path, source in zip(paths, (before, after)):
                if source is not None:
                    path.write_bytes(source if isinstance(source, bytes) else source.encode())
            out, err = io.StringIO(), io.StringIO()
            args = [str(paths[0]), str(paths[1]), *options]
            with redirect_stdout(out), redirect_stderr(err):
                code = profiler.main(args + (["--json"] if machine else []))
        if machine:
            self.assertEqual(err.getvalue(), "")
            report = json.loads(out.getvalue())
            self.assertEqual(report["schema_version"], 1)
            return code, report
        return code, out.getvalue() + err.getvalue()

    def test_example_detects_more_packets_despite_lower_bandwidth(self):
        example = ROOT / "examples"
        code, report = self.run_cli((example / "before.csv").read_bytes(),
                                    (example / "after.csv").read_bytes(), "--limit", "out_packets_s=10")
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "regression")
        self.assertEqual(report["metrics"]["out_packets_s"]["change_pct"], 25)
        self.assertEqual(report["metrics"]["out_bytes_s"]["change_pct"], -10)
        self.assertTrue(report["metrics"]["out_packets_s"]["regression"])

    def test_weighted_rates_and_counts(self):
        code, report = self.run_cli("\ufeff" + GOOD, GOOD)
        self.assertEqual((code, report["status"]), (0, "compared"))
        self.assertEqual(report["baseline"], {"frames": 2, "seconds": 0.04})
        self.assertEqual(report["metrics"]["in_bytes_s"]["baseline"], 250)
        self.assertEqual(report["metrics"]["in_packets_s"]["baseline"], 100)
        self.assertEqual(report["metrics"]["in_bytes_s"]["unit"], "B/s")
        self.assertNotIn("out_bytes_s", report["metrics"])

    def test_nearest_rank_p95(self):
        capture = "FrameTime,Replication/ServerReplicateActorTimeMS\n"
        capture += "".join(f"{i},{i * 2}\n" for i in range(20, 0, -1))
        _, report = self.run_cli(capture, capture)
        self.assertEqual(report["metrics"]["replication_p95_ms"]["candidate"], 38)
        self.assertEqual(report["metrics"]["frame_p95_ms"]["candidate"], 19)

    def test_late_columns_need_warmup_and_metadata_is_private(self):
        capture = ("EVENTS,FrameTime\n,0\n" + '"begin, route",20,700,2\n' +
                   HEADER + "[HasHeaderRowAtEnd],1,[commandline],SENSITIVE\n")
        self.assertEqual(self.run_cli(capture, capture)[0], 2)
        code, report = self.run_cli(capture, capture, "--skip", "1", "--frames", "1")
        self.assertEqual(code, 0)
        self.assertEqual(report["baseline"]["frames"], 1)
        self.assertEqual(report["metrics"]["in_bytes_s"]["baseline"], 700)
        self.assertNotIn("SENSITIVE", str(report))

    def test_boundary_and_multiple_limits(self):
        after = GOOD.replace("100,", "110,").replace("300,", "330,")
        code, report = self.run_cli(GOOD, after, "--limit", "in_bytes_s=10", "--limit", "in_packets_s=0")
        self.assertEqual((code, report["status"]), (0, "pass"))
        self.assertEqual(self.run_cli(GOOD, after, "--limit", "in_bytes_s=9.99")[0], 1)

    def test_zero_baseline(self):
        zero = HEADER + ",10,0,0\n"
        self.assertEqual(self.run_cli(zero, zero, "--limit", "in_bytes_s=0")[0], 0)
        code, report = self.run_cli(zero, GOOD, "--limit", "in_bytes_s=100")
        self.assertEqual(code, 1)
        self.assertIsNone(report["metrics"]["in_bytes_s"]["change_pct"])

    def test_different_column_order(self):
        other = "FrameTime,Replication/InPacketsPerFrame,Replication/InRate\n10,1,100\n30,3,300\n"
        code, report = self.run_cli(GOOD, other)
        self.assertEqual(code, 0)
        self.assertTrue(all(m["change_pct"] == 0 for m in report["metrics"].values()))

    def test_bad_captures(self):
        for bad in [None, b"\xff", "", HEADER, "FrameTime\n12\n", "Replication/InRate\n10\n",
                    HEADER + ",20,500\n", HEADER + ",20,,1\n", HEADER + ",20,1,1,2\n",
                    GOOD + "EVENTS,FrameTime,Replication/OutRate\n", GOOD + HEADER + ",2,3,4\n",
                    GOOD + "[HasHeaderRowAtEnd],1\n,1,2,3\n", GOOD + '"missing quote\n',
                    GOOD.replace("InRate", "OutRate"), GOOD.replace("InRate", "InPacketsPerFrame")]:
            with self.subTest(bad=bad):
                code, report = self.run_cli(GOOD, bad)
                self.assertEqual((code, report["status"]), (2, "error"))

    def test_invalid_numbers_and_counts(self):
        for line in [",0,1,1", ",-2,1,1", ",20,NaN,0", ",20,inf,3", ",1,1e400,0",
                     ",1,0,-1", ",10,1,1.25", ",20,private,1"]:
            with self.subTest(line=line):
                code, report = self.run_cli(GOOD, HEADER + line)
                self.assertEqual(code, 2)
                self.assertNotIn("private", report["error"])

    def test_bad_windows_or_limits(self):
        for args in [("--skip", "-1"), ("--frames", "0"), ("--frames", "3"), ("--skip", "2"),
                     ("--limit", "out_bytes_s=10"), ("--limit", "typo=1"), ("--limit", "in_bytes_s=-2"),
                     ("--limit", "in_bytes_s=inf"), ("--limit", "in_bytes_s"),
                     ("--limit", "in_bytes_s=1", "--limit", "in_bytes_s=2")]:
            with self.subTest(args=args):
                self.assertEqual(self.run_cli(GOOD, GOOD, *args)[0], 2)

    def test_human_output(self):
        code, report = self.run_cli(GOOD, GOOD, machine=False)
        self.assertEqual(code, 0)
        self.assertIn("packets/s", report)
        self.assertIn("COMPARED", report)
        code, error = self.run_cli(GOOD, None, machine=False)
        self.assertEqual(code, 2)
        self.assertIn("candidate", error)


if __name__ == "__main__":
    unittest.main()
