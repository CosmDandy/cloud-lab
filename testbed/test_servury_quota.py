"""Check the Servury row; use VPN_QUERY_TEST_URL for live MetricsQL tests."""

import json
import os
import runpy
import tempfile
import unittest
from contextlib import chdir
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
GRAFANA = Path("ansible/roles/observability/files/grafana")
DASHBOARD = GRAFANA / "dashboards/ops/remnawave-health.json"
URL = os.environ.get("VPN_QUERY_TEST_URL", "")
ANCHOR_ISO = "2024-02-04T10:00:00+00:00"
ANCHOR = int(datetime.fromisoformat(ANCHOR_ISO).timestamp())
DAY = 86400
QUOTA = 2e12


class DashboardTests(unittest.TestCase):
    def test_servury_has_its_own_row_and_stays_on_raw_traffic_panels(self):
        panels = {p["id"]: p for p in json.loads((ROOT / DASHBOARD).read_text())["panels"]}
        self.assertIn("ser-ams-01", panels[105]["title"])
        for pid in (23, 24, 25, 26):
            target = panels[pid]["targets"][0]
            self.assertTrue(target["instant"])
        for pid in (9, 12, 13, 14, 17, 18, 22):
            for target in panels[pid]["targets"]:
                self.assertIn('node_name!="ser-ams-01"', target["expr"])
        for pid in (6, 10):
            for target in panels[pid]["targets"]:
                self.assertNotIn("ser-ams-01", target["expr"])


@unittest.skipUnless(URL, "Requires a disposable VictoriaMetrics server")
class ServuryQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as work, chdir(work):
            for folder in ("ops", "network"):
                (GRAFANA / "dashboards" / folder).mkdir(parents=True)
            cls.generator = runpy.run_path(str(ROOT / GRAFANA / "mkdash.py"))
        lines = []
        for node in ("ser-ams-01", "hhh-ams-01"):
            rx, tx = 100_000, 100_000
            for edge in (ANCHOR, ANCHOR + 31 * DAY):
                for offset in range(-60, 75, 15):
                    # Whichever direction dominates changes within one window.
                    rx += 10 if offset > 0 else 1000
                    tx += {15: 0, 30: 40, 45: 0, 60: 0}.get(offset, 1000)
                    ts = (edge + offset) * 1000
                    lines.extend(
                        [
                            f'remnawave_node_basic_info{{node_uuid="{node}",node_name="{node}"}} 1 {ts}\n',
                            f'remnawave_node_network_rx_bytes_total{{node_uuid="{node}"}} {rx} {ts}\n',
                            f'remnawave_node_network_tx_bytes_total{{node_uuid="{node}"}} {tx} {ts}\n',
                        ]
                    )
        with urlopen(
            URL + "/api/v1/import/prometheus", data="".join(lines).encode(), timeout=20
        ) as response:
            response.read()
        with urlopen(URL + "/internal/force_flush", timeout=10) as response:
            response.read()

    def query(self, expr, at=ANCHOR + 60, paid_days=31, nodes=".*", anchor=ANCHOR_ISO):
        paid = datetime.fromtimestamp(ANCHOR + paid_days * DAY).astimezone().isoformat()
        query = self.generator["scoped"](
            self.generator["servury_query"](expr, anchor, paid),
        ).replace("now()", str(at)).replace("$node", nodes)
        params = urlencode({"query": query, "time": at, "nocache": "1"})
        try:
            with urlopen(URL + "/api/v1/query?" + params, timeout=10) as response:
                data = json.load(response)
        except HTTPError as error:
            self.fail(error.read().decode())
        self.assertEqual(data["status"], "success")
        return [float(r["value"][1]) for r in data["data"]["result"]]

    def test_usage_is_the_larger_window_total_not_the_sum_of_interval_maxima(self):
        self.assertEqual(self.query("used"), [40])
        self.assertEqual(self.query("used", nodes="hhh-ams-01"), [-2])

    def test_rollover_excludes_the_previous_windows_traffic(self):
        self.assertEqual(self.query("used", at=ANCHOR + 31 * DAY + 60), [40])
        self.assertEqual(
            self.query("period_end * 1000", at=ANCHOR + 31 * DAY + 60),
            [(ANCHOR + 62 * DAY) * 1000],
        )

    def test_renewal_increases_the_allowance_in_place(self):
        self.assertAlmostEqual(self.query("allowance", paid_days=7)[0] / QUOTA, 7 / 31)
        self.assertEqual(self.query("allowance", paid_days=38), [QUOTA])
        self.assertAlmostEqual(
            self.query("allowance", at=ANCHOR + 31 * DAY + 60, paid_days=38)[0] / QUOTA,
            7 / 31,
        )
        self.assertEqual(self.query("period_end * 1000"), [(ANCHOR + 31 * DAY) * 1000])

    def test_unknown_boundary_or_expired_payment_is_not_displayed_as_zero(self):
        self.assertEqual(self.query("used", anchor=None), [-1])
        at = ANCHOR + 31 * DAY + 60
        self.assertEqual(self.query("allowance", at=at), [-2])
        self.assertEqual(self.query("100 * used / allowance", at=at), [-2])


if __name__ == "__main__":
    unittest.main()
