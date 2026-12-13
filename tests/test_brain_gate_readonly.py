"""The verification gate must not race build-check by rewriting tracked state."""
import importlib.machinery
import importlib.util
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader("design_system_gate", str(Path(__file__).resolve().parents[1] / "ds"))
spec = importlib.util.spec_from_loader(loader.name, loader)
ds = importlib.util.module_from_spec(spec)
loader.exec_module(ds)


class BrainGateReadOnlyTest(unittest.TestCase):
    def test_gate_does_not_rewrite_scorecard(self):
        with TemporaryDirectory() as directory:
            scorecard = Path(directory) / "scorecard.json"
            before = b'{"ts":"2026-11-01T00:00:00Z","fixture":true}\n'
            scorecard.write_bytes(before)
            with patch.object(ds, "BRAIN_SCORECARD", str(scorecard)), redirect_stdout(io.StringIO()):
                ds.cmd_brain(["gate"])
            self.assertEqual(scorecard.read_bytes(), before)

    def test_timezone_mixture_and_future_signals_do_not_mask_stale_evidence(self):
        from datetime import UTC, datetime, timedelta

        now = datetime.now(UTC)
        old = (now - timedelta(days=12)).replace(tzinfo=None)
        newer = now - timedelta(days=8)
        future = now + timedelta(days=365)
        signals = [
            {"kind": "score_refresh", "ts": stamp.isoformat()}
            for stamp in (old, newer, future)
        ]
        self.assertAlmostEqual(ds.days_since_score_refresh(signals), 8, places=3)
        self.assertIsNone(ds.days_since_score_refresh(signals[-1:]))
        self.assertIsNone(ds.days_since_score_refresh([{"kind": "observation", "ts": now.isoformat()}]))

    def test_freshness_guidance_tracks_existing_warning_and_failure_thresholds(self):
        from contextlib import redirect_stderr

        with TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            signals = Path(directory) / "signals.yaml"
            scorecard = Path(directory) / "scorecard.json"
            signals.write_text("version: 1\nentries: []\n")
            scorecard.write_text("{}\n")
            for days, status, blocked in [(0, "current", False), (3, "review due", False),
                                          (8, "overdue", True), (None, "overdue", True)]:
                with self.subTest(days=days), \
                     patch.dict(ds.os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), \
                     patch.object(ds, "BRAIN_SIGNALS", str(signals)), \
                     patch.object(ds, "BRAIN_SCORECARD", str(scorecard)), \
                     patch.object(ds, "days_since_score_refresh", return_value=days), \
                     patch.object(ds, "agent_taste_check_status", return_value="ok"), \
                     redirect_stdout(io.StringIO()) as log, redirect_stderr(io.StringIO()):
                    summary.write_text("")
                    if blocked:
                        with self.assertRaises(SystemExit) as result:
                            ds.cmd_brain(["gate", "--enforce-freshness"])
                        self.assertNotEqual(result.exception.code, 0)
                    else:
                        ds.cmd_brain(["gate", "--enforce-freshness"])
                    text = summary.read_text()
                    self.assertIn(f"Review status | {status}", text)
                    self.assertEqual("--write-refresh-signal" in text, status != "current")
                    self.assertEqual("::warning::" in log.getvalue(), status == "review due")
                    self.assertEqual(signals.read_text(), "version: 1\nentries: []\n")
                    self.assertEqual(scorecard.read_text(), "{}\n")
