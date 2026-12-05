"""Evaluate the generated quota forecast on disposable VictoriaMetrics.

Set VPN_QUERY_TEST_URL to an empty server with retention covering February 2024.
"""

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

URL = os.environ.get("VPN_QUERY_TEST_URL", "")
DASHBOARD = (
    Path(__file__).resolve().parents[1]
    / "ansible/roles/observability/files/grafana/dashboards/ops/remnawave-health.json"
)
DAY = 86400
FEBRUARY = int(datetime(2024, 2, 1, tzinfo=timezone.utc).timestamp())


@unittest.skipUnless(URL, "Requires a disposable VictoriaMetrics server")
class QuotaForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        panels = json.loads(DASHBOARD.read_text())["panels"]
        cls.panels = {p["id"]: p for p in panels}
        cls.queries = {t["refId"]: t["expr"] for t in cls.panels[22]["targets"]}
        cls.emit(
            "steady", -7, [2, 4, 6, 8, 10, 12, 14, 10, 20, 30, 100, 10, 10, 30, 300]
        )
        cls.emit("gappy", 0, [20, 20, None])
        cls.emit("new", 0, [7, 7, 7])
        cls.emit("sparse", -3, [20, 30, 200, 40], partial_days=(-1,))
        cls.emit("missing", 0, [])
        with urlopen(URL + "/internal/force_flush", timeout=10) as response:
            response.read()

    @staticmethod
    def emit(node, start, daily_gb, partial_days=()):
        lines = []
        counter = 0
        uuid = node[::-1]
        for day, gb in enumerate(daily_gb, start=start):
            if gb is None:
                continue
            first_sample = (DAY // 2 if day in partial_days else 0) + 15
            for second in range(first_sample, DAY + 1, 15):
                ts = (FEBRUARY + day * DAY + second) * 1000
                counter += gb * 1e9 / (DAY // 15)
                for direction in ("rx", "tx"):
                    lines.append(
                        f'remnawave_node_network_{direction}_bytes_total{{node_uuid="{uuid}"}} '
                        f"{counter / 2:.6f} {ts}\n"
                    )
        for day in range(9):
            ts = (FEBRUARY + day * DAY + DAY // 2) * 1000
            lines.extend(
                [
                    f'remnawave_node_basic_info{{node_uuid="{uuid}",node_name="{node}"}} 1 {ts}\n',
                    f'remnawave_node_status{{node_uuid="{uuid}"}} 1 {ts}\n',
                    f'remnawave_node_network_tx_bytes_per_sec{{node_uuid="{uuid}"}} 1 {ts}\n',
                    f'remnawave_node_network_rx_bytes_per_sec{{node_uuid="{uuid}"}} 2 {ts}\n',
                ]
            )
        with urlopen(
            URL + "/api/v1/import/prometheus", data="".join(lines).encode(), timeout=20
        ) as response:
            response.read()

    def query(self, ref_id, day=4, nodes="steady|gappy|missing"):
        as_of = FEBRUARY + (day - 1) * DAY + DAY // 2
        # Freeze the wall clock in the query without changing its day windows.
        expr = self.queries[ref_id].replace("now()", str(as_of)).replace("$node", nodes)
        params = urlencode({"query": expr, "time": as_of, "nocache": "1"})
        with urlopen(URL + "/api/v1/query?" + params, timeout=10) as response:
            data = json.load(response)
        self.assertEqual(data["status"], "success")
        return {
            r["metric"]["node_name"]: float(r["value"][1])
            for r in data["data"]["result"]
        }

    def test_fact_excludes_previous_month_and_today_and_projects_leap_february(self):
        self.assertAlmostEqual(self.query("A")["steady"], 60)
        self.assertAlmostEqual(self.query("B")["steady"], 6)
        self.assertAlmostEqual(self.query("E")["steady"], 100)
        expected = 60 + (8 + 10 + 12 + 14 + 60) / 7 * 26
        self.assertAlmostEqual(self.query("C")["steady"], expected)
        self.assertAlmostEqual(self.query("D")["steady"], expected / 10)

    def test_forecast_on_the_first_day_without_reported_usage(self):
        self.assertEqual(self.query("A", day=1), {})
        self.assertEqual(self.query("E", day=1), {})
        self.assertAlmostEqual(self.query("C", day=1)["steady"], 8 * 29)

    def test_each_completed_day_replaces_the_oldest_prior_day(self):
        expected = 10 + (4 + 6 + 8 + 10 + 12 + 14 + 10) / 7 * 28
        self.assertAlmostEqual(self.query("C", day=2)["steady"], expected)
        self.assertAlmostEqual(self.query("C", day=8)["steady"], 870)
        self.assertAlmostEqual(self.query("C", day=9)["steady"], 1848.75)
        self.assertAlmostEqual(self.query("D", day=9)["steady"], 184.875)

    def test_new_node_waits_for_three_completed_days_without_history(self):
        self.assertEqual(self.query("C", day=3, nodes="new"), {})
        self.assertAlmostEqual(self.query("C", nodes="new")["new"], 29 * 7)

    def test_ignores_partial_prior_days_without_treating_them_as_zero(self):
        self.assertEqual(self.query("C", day=1, nodes="sparse"), {})
        self.assertAlmostEqual(
            self.query("C", day=2, nodes="sparse")["sparse"],
            40 + (20 + 30 + 40) / 3 * 28,
        )

    def test_suppresses_forecast_but_keeps_reported_usage_when_coverage_is_low(self):
        self.assertAlmostEqual(self.query("A")["gappy"], 40, places=2)
        coverage = self.query("E")
        self.assertAlmostEqual(coverage["gappy"], 200 / 3)
        self.assertEqual(coverage["missing"], 0)
        self.assertEqual(set(self.query("C")), {"steady"})

    def test_respects_dashboard_node_filter(self):
        self.assertEqual(set(self.query("E", nodes="gappy")), {"gappy"})
        self.assertEqual(self.query("C", nodes="gappy"), {})

    def test_node_range_queries_put_each_nodes_lines_together_in_name_order(self):
        as_of = FEBRUARY + DAY // 2
        for panel_id, label, expected in (
            (1, "node_name", ["gappy", "new", "steady"]),
            (
                6,
                "node_legend",
                [
                    "gappy",
                    "gappy · приём",
                    "new",
                    "new · приём",
                    "steady",
                    "steady · приём",
                ],
            ),
        ):
            with self.subTest(panel_id=panel_id):
                targets = self.panels[panel_id]["targets"]
                self.assertEqual(len(targets), 1)
                params = urlencode(
                    {
                        "query": targets[0]["expr"].replace(
                            "$node", "gappy|new|steady"
                        ),
                        "start": as_of,
                        "end": as_of + 60,
                        "step": 60,
                    }
                )
                with urlopen(
                    URL + "/api/v1/query_range?" + params, timeout=10
                ) as response:
                    result = json.load(response)["data"]["result"]
                self.assertEqual([r["metric"][label] for r in result], expected)


class NodeRowOrderTests(unittest.TestCase):
    def test_health_tables_and_bars_sort_rows_by_node_name(self):
        panels = {p["id"]: p for p in json.loads(DASHBOARD.read_text())["panels"]}
        for panel_id in (12, 13, 17, 18, 22):
            with self.subTest(panel_id=panel_id):
                panel = panels[panel_id]
                self.assertEqual(
                    panel["transformations"][-1],
                    {
                        "id": "sortBy",
                        "options": {"sort": [{"field": "Нода", "desc": False}]},
                    },
                )
                if panel["type"] == "table":
                    self.assertEqual(
                        panel["options"]["sortBy"],
                        [{"displayName": "Нода", "desc": False}],
                    )

    def test_probe_matrix_sorts_nodes_before_pivoting_to_columns(self):
        traffic = DASHBOARD.parents[1] / "network/vpn-traffic.json"
        matrix = next(
            p for p in json.loads(traffic.read_text())["panels"] if p["id"] == 64
        )
        self.assertEqual(
            matrix["transformations"][2],
            {
                "id": "sortBy",
                "options": {"sort": [{"field": "node", "desc": False}]},
            },
        )
        self.assertEqual(matrix["transformations"][3]["id"], "groupingToMatrix")


if __name__ == "__main__":
    unittest.main()
