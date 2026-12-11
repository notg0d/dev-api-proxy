from decimal import Decimal
import unittest
from unittest.mock import patch

import request_telemetry as telemetry
from session_cost import SessionUsage
from startup_status import DashboardStatus, TerminalStyle, _cell_width, _traffic_plot, build_dashboard
from terminal_dashboard import Dashboard
from version import VERSION


def stats():
    return {"http_requests_total": 0, "http_requests_active": 0,
            "upstream_retries_total": 0, "http_errors_total": 0}


class DashboardMotionTests(unittest.TestCase):
    def test_sampling_uses_real_elapsed_time_and_is_independent_of_health_polling(self):
        ui = Dashboard(mode="combined", host="127.0.0.1", port=8789, stats=stats(),
                       summary=lambda style: [], interactive=True, log=None)
        ui.last_sample_at = 10.0
        ui.stats["http_requests_total"] = 6
        for now in (10.25, 10.5, 10.75):
            ui.sample_traffic(now)
        self.assertEqual(tuple(ui.activity), ())
        ui.sample_traffic(12.0)
        self.assertEqual(tuple(ui.activity), (3.0,))
        self.assertEqual(tuple(ui.activity_durations), (2.0,))
        ui.sample_traffic(13.0)
        self.assertEqual(tuple(ui.activity), (3.0, 0.0))

    def test_plot_preserves_unobserved_intervals_and_weights_rate_by_duration(self):
        plot, peak, average, _ = _traffic_plot((4.0, 2.0), (1.0, 2.0), width=60,
                                            height=2, age=1.0, unicode=False)
        self.assertEqual(peak, 4)
        self.assertAlmostEqual(average, 8 / 3)
        self.assertTrue(all(line[8:60] == " " * 52 for line in plot))
        self.assertTrue(all(line.endswith(" ") for line in plot))

    def test_plot_statistics_exclude_samples_outside_the_visible_time_window(self):
        _, scale, average, peak = _traffic_plot((100, 2, 4), (50, 50, 20), width=60,
            height=2, age=0, unicode=False)
        self.assertEqual(scale, 4)
        self.assertEqual(peak, 4)
        self.assertAlmostEqual(average, (40 * 2 + 20 * 4) / 60)

    def test_motion_frames_change_without_changing_measurements_and_pause_is_stable(self):
        options = dict(mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
            status=DashboardStatus(phase="Ready", requests=123, uptime=10), terminal=TerminalStyle(120, color=True),
            rows=36, activity=(0, 2, 0, 1), activity_durations=(1, 1, 1, 1))
        frames = [build_dashboard(**options, motion_time=index / 30).lines for index in range(30)]
        self.assertGreater(len(set(frames)), 20)
        for frame in frames:
            self.assertEqual(len(frame), 36)
            self.assertTrue(all(_cell_width(line) == 120 for line in frame))
            self.assertIn("123", "\n".join(frame))
            self.assertIn("1.0 now", "\n".join(frame))
        paused = [build_dashboard(**options, animations=False, motion_time=index).lines for index in (0, 3, 50)]
        self.assertEqual(paused[0], paused[1])
        self.assertEqual(paused[1], paused[2])

    def test_tps_remains_visible_with_cost_on_standard_and_narrow_dashboards(self):
        session = telemetry.SessionSnapshot("test", "xingchi", "gpt-6.1-sol", "/v1/responses", 2, 1, 0,
            "sse", "streaming", 1000, Decimal("0.00224"), "usage; inferred price", 120, False)
        for columns, rows in ((40, 18), (80, 24), (120, 36)):
            for view in ("dashboard", "sessions"):
                with self.subTest(columns=columns, view=view):
                    frame = build_dashboard(mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
                        status=DashboardStatus(phase="Ready", active=1), terminal=TerminalStyle(columns),
                        rows=rows, view=view, sessions=(session,))
                    text = "\n".join(frame.lines)
                    self.assertIn("TPS 60.0 avg", text)
                    self.assertIn("$0.0022", text)

    def test_no_color_contains_no_ansi_and_ascii_fallback_has_exact_dimensions(self):
        for columns, rows in ((24, 12), (40, 18), (80, 24), (120, 36)):
            frame = build_dashboard(mode="combined", version=VERSION, base_url="http://127.0.0.1:8789",
                status=DashboardStatus(), terminal=TerminalStyle(columns, color=False, unicode=False), rows=rows,
                motion_time=0.5, activity=(0, 5, 0))
            self.assertEqual(len(frame.lines), rows)
            self.assertTrue(all(len(line) == columns for line in frame.lines))
            self.assertNotRegex("\n".join(frame.lines), r"[^\x20-\x7e\n]")


class SessionThroughputTests(unittest.TestCase):
    def test_waiting_rough_reported_and_zero_time_rates(self):
        trace = telemetry.RequestTrace("primary", "POST", "/v1/responses", started_at=10.0)
        telemetry.register_request(trace)
        self.addCleanup(telemetry.unregister_request, trace)
        with patch("request_telemetry.time.monotonic", return_value=12.0):
            self.assertEqual(telemetry.active_sessions()[0].tps_label, "TPS waiting for output")
            trace.usage.observe({"type": "response.output_text.delta", "delta": "abcd" * 20})
            self.assertEqual(telemetry.active_sessions()[0].tps_label, "TPS 10.0 avg (rough)")
            trace.usage.observe({"response": {"usage": {"input_tokens": 100, "output_tokens": 40}}})
            self.assertEqual(telemetry.active_sessions()[0].tps_label, "TPS 20.0 avg (usage)")
        with patch("request_telemetry.time.monotonic", return_value=10.0):
            self.assertEqual(telemetry.active_sessions()[0].tps_label, "TPS waiting for output")

    def test_retries_keep_output_totals_without_double_counting_cumulative_usage(self):
        usage = SessionUsage(input_tokens=100, output_tokens=20)
        usage.next_attempt("primary", "gpt-5")
        for _ in range(2):
            usage.observe({"usage": {"input_tokens": 50, "output_tokens": 10}})
        self.assertEqual(usage.total_output_tokens, 30)
        self.assertFalse(usage.output_rough)
