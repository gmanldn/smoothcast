import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import stall_capture_analysis as sca


def run(**fields):
    """Twenty 0.5 s samples; callables in *fields* map the index to a value."""
    rows = []
    for i in range(20):
        row = {"t": 100 + i * 0.5, "enc_out": 50 + i * 0.5, "seg_age": 1.0, "send_q": 0,
               "retrans": 0, "psi_cpu": 3.0, "psi_mem": 0.0, "psi_io": 0.0}
        for key, value in fields.items():
            row[key] = value(i) if callable(value) else value
        rows.append(row)
    return rows


class ClassifyTests(unittest.TestCase):
    def test_healthy_window_points_at_the_receiver(self):
        result = sca.classify_window(run())
        self.assertEqual(result["verdict"], "receiver-side")

    def test_encoder_dip_is_detected(self):
        # Encoder output stops advancing for 4 s in the middle.
        result = sca.classify_window(run(enc_out=lambda i: 50 + (min(i, 6) + max(0, i - 14)) * 0.5))
        self.assertEqual(result["verdict"], "encoder")
        self.assertIn("below", result["causes"][0]["evidence"])

    def test_stale_segments_mean_production(self):
        result = sca.classify_window(run(seg_age=lambda i: 8.0 if i > 12 else 1.0))
        self.assertEqual(result["verdict"], "production")

    def test_send_queue_backlog_means_delivery(self):
        result = sca.classify_window(run(send_q=lambda i: 900_000 if i > 14 else 0))
        self.assertEqual(result["verdict"], "delivery")

    def test_retransmit_burst_means_delivery(self):
        result = sca.classify_window(run(retrans=lambda i: i))
        self.assertEqual(result["verdict"], "delivery")

    def test_host_pressure_is_reported_even_alongside_other_causes(self):
        result = sca.classify_window(run(psi_mem=12.0, send_q=lambda i: 900_000))
        kinds = [c["kind"] for c in result["causes"]]
        self.assertEqual(kinds[0], "delivery")
        self.assertIn("host-pressure", kinds)

    def test_missing_signals_do_not_crash(self):
        self.assertEqual(sca.classify_window([])["verdict"], "receiver-side")
        self.assertEqual(sca.classify_window([{"t": 1.0}])["verdict"], "receiver-side")


class ParsingTests(unittest.TestCase):
    SS = (
        "Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
        "0      524288 192.168.0.200:8767 192.168.0.160:41234\n"
        "\t cubic rto:216 rtt:15.5/4.3 mss:1448 retrans:0/7 bytes_acked:99\n"
        "0      0      127.0.0.1:8767 127.0.0.1:50000\n"
        "\t cubic rtt:0.1/0.0 retrans:0/99\n"
    )

    def test_ss_ignores_loopback_and_reads_receiver_connection(self):
        net = sca.parse_ss(self.SS)
        self.assertEqual(net["send_q"], 524288)
        self.assertEqual(net["retrans"], 7)
        self.assertEqual(net["peers"], 1)
        self.assertAlmostEqual(net["rtt_ms"], 15.5)

    def test_ss_with_state_column(self):
        text = "ESTAB 0 1000 10.0.0.1:8767 10.0.0.2:999\n\t rtt:2.0/1.0 retrans:0/1\n"
        self.assertEqual(sca.parse_ss(text)["send_q"], 1000)

    def test_progress_tail_uses_latest_out_time(self):
        text = "out_time_us=1000000\nprogress=continue\nout_time_us=2500000\nprogress=continue\n"
        self.assertEqual(sca.parse_progress_tail(text), 2.5)
        self.assertIsNone(sca.parse_progress_tail(""))

    def test_window_before_selects_the_lead_up(self):
        rows = [{"t": float(i)} for i in range(30)]
        self.assertEqual([r["t"] for r in sca.window_before(rows, 20.0, 5.0)], [15.0, 16.0, 17.0, 18.0, 19.0, 20.0])


if __name__ == "__main__":
    unittest.main()
