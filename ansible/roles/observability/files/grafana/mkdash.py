#!/usr/bin/env python3
"""
Собирает оба VPN-дашборда: «трафик и качество» и «здоровье нод».

Пишется кодом, а не руками в JSON: панелей полтора десятка, и половина из них
отличается только запросом и подписью — в редакторе это час кликов и
гарантированное расхождение стилей между панелями.

Запуск из корня репозитория: python3 ansible/roles/observability/files/grafana/mkdash.py
"""

import json
import re
from datetime import datetime

DS = {"type": "prometheus", "uid": "victoriametrics"}
OUT = "ansible/roles/observability/files/grafana/dashboards"

# Metrics a VPN node pushes itself: `instance` is the node name, so the "Нода"
# selector narrows them directly. The panel's remnawave_* series carry the node
# only as node_name on remnawave_node_basic_info, and every one of them joins
# through it. gatus, the probe and the peer-users lookups are not per node and
# stay as they are.
NODE_METRICS = {
    "hy2_collector_up",
    "hy2_drops_total",
    "hy2_rx_bytes_total",
    "hy2_tx_bytes_total",
    "node_cpu_seconds_total",
    "node_netstat_TcpExt_TCPSynRetrans",
    "node_netstat_Tcp_OutSegs",
    "node_netstat_Tcp_RetransSegs",
    "node_netstat_Udp_RcvbufErrors",
    "node_network_receive_bytes_total",
    "node_network_transmit_bytes_total",
    "node_tcp_dsack_received_total",
    "node_tcp_lost_retransmit_total",
    "node_tcp_retrans_segs_total",
    "vpn_client_tcp_retrans_bytes_total",
    "vpn_client_tcp_rtt_ms",
    "vpn_client_tcp_sent_bytes_total",
    "xray_inbound_traffic_bytes_total",
    "xray_up",
    "xray_user_traffic_bytes_total",
}
NODE_MATCHER = {m: 'instance=~"$node"' for m in NODE_METRICS}
NODE_MATCHER["remnawave_node_basic_info"] = 'node_name=~"$node"'
SELECTOR = re.compile(
    r'(?<![\w"])(' + "|".join(sorted(NODE_MATCHER)) + r')(?![\w"])(\{[^}]*\})?'
)

NODE_VAR = {
    "name": "node",
    "label": "Node",
    "type": "query",
    "datasource": DS,
    "definition": "label_values(xray_up, instance)",
    "query": {"query": "label_values(xray_up, instance)", "refId": "node"},
    "multi": True,
    "includeAll": True,
    "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
    "refresh": 2,
    "sort": 1,
}


def scoped(expr):
    """Add the node selector to every per-node metric in expr."""

    def add(m):
        matcher = NODE_MATCHER[m.group(1)]
        inner = (m.group(2) or "{}")[1:-1].strip()
        return f"{m.group(1)}{{{matcher}{', ' + inner if inner else ''}}}"

    return SELECTOR.sub(add, expr)


# Several probes (office, home) push the same series, told apart only by
# `instance`; the probe row repeats per $probe value.
PROBE_METRIC = re.compile(r'(?<![\w"])(vpn_probe_\w+)(\{[^}]*\})?')


def probe_scoped(expr):
    def add(m):
        inner = (m.group(2) or "{}")[1:-1].strip()
        sel = 'instance=~"$probe"'
        return f"{m.group(1)}{{{sel}{', ' + inner if inner else ''}}}"

    return PROBE_METRIC.sub(add, expr)


PROBE_VAR = {
    "name": "probe",
    "label": "Probe",
    "type": "query",
    "datasource": DS,
    "definition": "label_values(vpn_probe_last_run_timestamp_seconds, instance)",
    "query": {
        "query": "label_values(vpn_probe_last_run_timestamp_seconds, instance)",
        "refId": "probe",
    },
    "multi": True,
    "includeAll": True,
    "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
    "refresh": 2,
    "sort": 1,
}


# Same volume gate as the alerts in vmalert/alerts.yaml: below 64 KiB/s a
# connection is mostly idle, and a share computed from a few retransmitted
# bytes over a few sent ones reads as "100 % loss" while nobody suffers.
ACTIVE_BPS = 65536

# Collectors push every 30 s. Gaps shorter than this are glitches and get
# bridged; longer ones are real absences (client gone, node down) and must stay
# visible instead of being drawn over with a straight line.
SPAN_MS = 300000


def target(expr, legend, interval=None):
    t = {
        "datasource": DS,
        "expr": expr,
        "legendFormat": legend,
        "refId": "A",
        "range": True,
    }
    if interval:
        t["interval"] = interval
    return t


def panel(
    pid,
    title,
    x,
    y,
    w,
    h,
    exprs,
    unit="short",
    desc="",
    stack=False,
    kind="timeseries",
    calcs=("mean", "max"),
    bars=False,
    interval=None,
    decimals=None,
    minimum=None,
):
    custom = {
        "lineWidth": 1,
        "fillOpacity": 18 if stack or bars else 8,
        "showPoints": "never",
        "spanNulls": SPAN_MS,
    }
    if bars:
        custom["drawStyle"] = "bars"
        custom["fillOpacity"] = 80
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    defaults = {"unit": unit, "custom": custom}
    if decimals is not None:
        defaults["decimals"] = decimals
    if minimum is not None:
        defaults["min"] = minimum
    return {
        "id": pid,
        "type": kind,
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "legend": {
                "displayMode": "table",
                "placement": "bottom",
                "showLegend": True,
                "calcs": list(calcs),
            },
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "targets": [
            dict(target(e, leg, interval), refId=chr(65 + i))
            for i, (e, leg) in enumerate(exprs)
        ],
    }


def stat(
    pid,
    title,
    x,
    y,
    w,
    h,
    exprs,
    unit="short",
    desc="",
    steps=None,
    decimals=None,
    instant=False,
    mappings=None,
):
    defaults = {
        "unit": unit,
        "thresholds": {
            "mode": "absolute",
            "steps": steps or [{"color": "green", "value": None}],
        },
    }
    if decimals is not None:
        defaults["decimals"] = decimals
    if mappings:
        defaults["mappings"] = mappings
    targets = []
    for i, (e, leg) in enumerate(exprs):
        t = dict(target(e, leg), refId=chr(65 + i))
        if instant:
            t.update({"instant": True, "range": False})
        targets.append(t)
    return {
        "id": pid,
        "type": "stat",
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "textMode": "auto",
            "colorMode": "background",
            "graphMode": "none" if instant else "area",
        },
        "targets": targets,
    }


def timeline(pid, title, x, y, w, h, exprs, desc="", mappings=None, interval=None):
    """State timeline: one lane per series, colour by value mapping."""
    return {
        "id": pid,
        "type": "state-timeline",
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {
            "defaults": {
                "mappings": mappings or [],
                "thresholds": {
                    "mode": "absolute",
                    "steps": [
                        {"color": "red", "value": None},
                        {"color": "yellow", "value": 0.5},
                        {"color": "green", "value": 0.99},
                    ],
                },
                "color": {"mode": "thresholds"},
            },
            "overrides": [],
        },
        "options": {
            "showValue": "never",
            "mergeValues": True,
            "rowHeight": 0.8,
            "legend": {"showLegend": False},
        },
        "targets": [
            dict(target(e, leg, interval), refId=chr(65 + i))
            for i, (e, leg) in enumerate(exprs)
        ],
    }


def row(pid, title, y):
    return {
        "id": pid,
        "type": "row",
        "title": title,
        "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
        "panels": [],
    }


# Client series carry only `peer` (an IP) and xray's own carry `user` (a panel
# id). vpn_peer_user / vpn_user_info from the peer-users exporter put a name on
# both. The `unless` branch keeps a series visible, nameless, when the lookup
# has not seen it — a plain join would make it vanish from the graph.
def named(expr):
    return (
        f"({expr}) * on (peer) group_left (username) vpn_peer_user"
        f" or (({expr}) unless on (peer) vpn_peer_user)"
    )


def named_user(expr):
    return (
        f"({expr}) * on (user) group_left (username) vpn_user_info"
        f" or (({expr}) unless on (user) vpn_user_info)"
    )


# Only VPN nodes run xray_up; joining on it keeps the control plane (which
# also pushes node-exporter) out without a hard-coded host list.
def vpn_nodes(expr):
    return f"({expr}) and on (instance) xray_up"


RETRANS_ENOUGH = "increase(node_tcp_retrans_segs_total[1h]) > 1000"

# The VM's real interfaces: what the hoster sees and bills. Container, bridge
# and tunnel devices would count the same bytes a second time.
IFACE = 'device!~"lo|docker.*|veth.*|br-.*|amn.*|awg.*|wg.*"'
EGRESS = f"rate(node_network_transmit_bytes_total{{{IFACE}}}[5m])"
INGRESS = f"rate(node_network_receive_bytes_total{{{IFACE}}}[5m])"


# The node agent reports the host's main interface counters (/proc/net/dev of
# eth0) to the panel, which exports them. Same bytes as node-exporter, but the
# panel has them from the minute a node is registered — node-exporter on
# sto-03/04 started a day and a half later and the month came out 30 GB short
# of the hoster's figure. Labelled `instance` like the node-exporter series.
RW_NODE = "* on (node_uuid) group_left (node_name) remnawave_node_basic_info"

# The probe marks hosts the panel has switched off with host_enabled == 0 and
# does not test them: they must not count as failures, and the grid shows them
# as -1 ("Отключена") instead of an empty cell.
PROBE_OFF = "last_over_time(vpn_probe_host_enabled[15m]) == 0"
UNLESS_OFF = f" unless on (instance, host) ({PROBE_OFF})"
OFF_MAPPING = [
    {
        "type": "value",
        "options": {"-1": {"text": "Отключена", "color": "gray", "index": 0}},
    }
]


def iface_bytes(window, offset="", roster="remnawave_node_basic_info"):
    return label_instance(
        f"sum by (node_uuid) (increase(remnawave_node_network_rx_bytes_total[{window}]"
        f"{offset}) + increase(remnawave_node_network_tx_bytes_total[{window}]{offset}))"
        f" * on (node_uuid) group_left (node_name) {roster}"
    )


def label_instance(expr):
    return f'label_replace({expr}, "instance", "$1", "node_name", "(.*)")'


HOSTER_LIMIT = 1e12
SERVURY_NODE = "ser-ams-01"
SERVURY_LIMIT = 2_000_000_000_000
SERVURY_PERIOD = 31 * 86400
CALENDAR_ROSTER = f'remnawave_node_basic_info{{node_name!="{SERVURY_NODE}"}}'
SERVURY_ROSTER = f'remnawave_node_basic_info{{node_name="{SERVURY_NODE}"}}'

# Estimate the first billing boundary from the first guest boot. The initial
# window is fully paid; extend paid_until on renewal without moving the anchor.
SERVURY_WINDOW_START = "2026-12-04T08:16:24Z"
SERVURY_PAID_UNTIL = "2027-01-04T08:16:24Z"


def servury_query(result, window_start, paid_until):
    if window_start is None:
        return "vector(-1)"
    anchor = int(datetime.fromisoformat(window_start).timestamp())
    paid = int(datetime.fromisoformat(paid_until).timestamp()) if paid_until else 0
    return f"""WITH (
  as_of = now(),
  period_start = {anchor} + {SERVURY_PERIOD} * floor((as_of - {anchor}) / {SERVURY_PERIOD}),
  period_end = period_start + {SERVURY_PERIOD},
  roster = group by (node_uuid) ({SERVURY_ROSTER} @ as_of),
  traffic(counter) = sum(increase(
    ((counter and on (node_uuid) roster) if (time() >= period_start))[31d:30s] @ as_of
  )),
  rx = traffic(remnawave_node_network_rx_bytes_total),
  tx = traffic(remnawave_node_network_tx_bytes_total),
  used = max(rx, tx) if (rx and tx),
  allowance = {SERVURY_LIMIT} * clamp_max(({paid} - period_start) / {SERVURY_PERIOD}, 1)
    if ({paid} > period_start)
) (({result}) if (as_of >= {anchor})) or vector(-2)"""


def quota_query(result):
    # Sum whole UTC days to get exact calendar months, including February.
    # Each increase ends at midnight and belongs to the day before it.
    return f"""WITH (
  cutoff = floor(now() / 86400) * 86400 - (day_of_month(now()) - 1) * 86400,
  previous_cutoff = cutoff - days_in_month(cutoff - 1) * 86400,
  month_total(daily, boundary) = sum_over_time(
    (daily if (month(time() - 1) == month(boundary - 1)))[31d:1d] @ boundary
  ),
  roster = group by (node_uuid, node_name) ({CALENDAR_ROSTER} @ now()),
  by_node(values) = sum by (node_name) (
    values * on (node_uuid) group_left (node_name) roster
  ),
  with_pool(values, pool) = values or label_set(pool, "node_name", "Весь пул"),
  rx = remnawave_node_network_rx_bytes_total,
  tx = remnawave_node_network_tx_bytes_total,
  node_usage(boundary) = 100 * by_node(month_total(increase(rx[1d]) + increase(tx[1d]), boundary)) / {HOSTER_LIMIT:.0f},
  pool_usage(boundary) = sum(node_usage(boundary)) / count(roster),
  usage(boundary) = with_pool(node_usage(boundary), pool_usage(boundary)),
  budget_gb = with_pool(group by (node_name) (roster), count(roster)) * {HOSTER_LIMIT / 1e9:.0f},
  headroom(boundary) = (1 - usage(boundary) / 100) * budget_gb,
  samples = (count_over_time(rx[1d]) + count_over_time(tx[1d])) / 2,
  node_coverage(boundary) = clamp_max(
    100 * by_node(month_total(samples, boundary)) / (days_in_month(boundary - 1) * 5760), 100
  ) or sum by (node_name) (roster * 0),
  coverage(boundary) = with_pool(node_coverage(boundary), min(node_coverage(boundary))),
  incomplete = (coverage(previous_cutoff) < 95) or (coverage(cutoff) < 95),
  mark_partial(values) = label_replace(
    values and on (node_name) incomplete, "node_name", "$1 *", "node_name", "(.*)"
  ) or (values unless on (node_name) incomplete)
) {result}"""


def quota_forecast_query(result):
    # At the start of the month, fill the seven-day window with prior days.
    # Use their pace only for future days, never for the observed month total.
    return f"""WITH (
  as_of = now(),
  midnight = floor(as_of / 86400) * 86400,
  elapsed_days = day_of_month(midnight) - 1,
  month_start = midnight - elapsed_days * 86400,
  month_total(daily) = sum_over_time((daily if (time() > month_start))[31d:1d] @ midnight),
  roster = group by (node_uuid, node_name) ({CALENDAR_ROSTER} @ as_of),
  by_node(values) = sum by (node_name) (values * on (node_uuid) group_left (node_name) roster),
  zero = sum by (node_name) (roster * 0),
  rx = remnawave_node_network_rx_bytes_total,
  tx = remnawave_node_network_tx_bytes_total,
  daily_gb = (increase(rx[1d]) + increase(tx[1d])) / 1e9,
  samples = (count_over_time(rx[1d]) + count_over_time(tx[1d])) / 2,
  used_gb = by_node(month_total(daily_gb)),
  coverage = clamp_max(100 * by_node(month_total(samples)) / (elapsed_days * 5760), 100)
    or (zero if (elapsed_days > 0)),
  prior = (daily_gb if (samples >= 0.95 * 5760) if (time() <= month_start))[7d:1d] @ midnight,
  prior_gb = by_node(sum_over_time(prior)) or zero,
  prior_days = by_node(count_over_time(prior)) or zero,
  pace_days = elapsed_days + prior_days,
  actual = used_gb or (zero if (elapsed_days == 0)),
  forecast_gb = (actual + (days_in_month(midnight) - elapsed_days) * (actual + prior_gb) / pace_days)
    if (pace_days >= 3) if ((coverage >= 95) or (zero if (elapsed_days == 0))),
  quota_pct(gb) = 100 * gb / {HOSTER_LIMIT / 1e9:.0f}
) {result}"""


# Receive series carry this legend suffix; mirrored() draws them below zero.
RX = " · приём"


def mirrored(p, hide_legend=False):
    """Send above zero, receive below it, each in its own stack."""
    props = [{"id": "custom.transform", "value": "negative-Y"}]
    if p["fieldConfig"]["defaults"]["custom"].get("stacking"):
        props.append(
            {"id": "custom.stacking", "value": {"mode": "normal", "group": "B"}}
        )
    if hide_legend:
        props.append(
            {
                "id": "custom.hideFrom",
                "value": {"legend": True, "tooltip": False, "viz": False},
            }
        )
    p["fieldConfig"]["overrides"].append(
        {"matcher": {"id": "byRegexp", "options": f".*{RX}$"}, "properties": props}
    )
    return p


# Bars over the dashboard's own range instead of fixed days: a 6 h window gets
# 5-minute buckets, a week about 2-hour ones. Grafana stamps a bar at the start
# of its bucket and increase[] looks back, so the window is turned forward.
BUCKET = "[$__interval] offset -$__interval"
BUCKETS = 72


def bucketed(p):
    p["maxDataPoints"] = BUCKETS
    return p


# Counted against the panel's node list, so a node that stopped pushing
# altogether shows up too, not only one that reports a collector as down.
def nodes_without(metric):
    return f"(count(remnawave_node_basic_info) - (count({metric} == 1) or vector(0)))"


# sto-03/04 carry per-node copies of the inbounds with a -STO3/-STO4 suffix;
# for "which transport do people use" they are the same transport.
def base_tag(expr):
    return f'label_replace({expr}, "tag", "$1", "tag", "(.*?)(-STO[0-9]+)?")'


def table(pid, title, x, y, w, h, columns, desc=""):
    """Instant queries merged into one row per label set; columns: (expr, header, unit)."""
    return {
        "id": pid,
        "type": "table",
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {
            "defaults": {},
            "overrides": [
                {
                    "matcher": {"id": "byName", "options": header},
                    "properties": [
                        {"id": "unit", "value": unit},
                        {"id": "decimals", "value": 1},
                    ],
                }
                for _, header, unit in columns
            ],
        },
        "options": {
            "showHeader": True,
            "sortBy": [{"displayName": columns[0][1], "desc": True}],
        },
        "targets": [
            {
                "datasource": DS,
                "expr": expr,
                "refId": chr(65 + i),
                "instant": True,
                "range": False,
                "format": "table",
            }
            for i, (expr, _, _) in enumerate(columns)
        ],
        "transformations": [
            {"id": "merge", "options": {}},
            {
                "id": "organize",
                "options": {
                    "excludeByName": {"Time": True},
                    "renameByName": {
                        f"Value #{chr(65 + i)}": header
                        for i, (_, header, _) in enumerate(columns)
                    },
                },
            },
        ],
    }


def sort_rows(field):
    return {"id": "sortBy", "options": {"sort": [{"field": field, "desc": False}]}}


def sort_node_rows(p):
    p["transformations"][-1]["options"]["renameByName"]["node_name"] = "Нода"
    p["transformations"].append(sort_rows("Нода"))
    if p["type"] == "table":
        p["options"]["sortBy"] = [{"displayName": "Нода", "desc": False}]


def quota_bars(p, orientation, threshold):
    p["type"] = "barchart"
    p["options"] = {
        "xField": "Нода",
        "orientation": orientation,
        "stacking": "none",
        "showValue": "always",
        "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
        "tooltip": {"mode": "multi", "sort": "desc"},
    }
    p["fieldConfig"]["defaults"] = {
        "thresholds": {
            "mode": "absolute",
            "steps": [
                {"color": "transparent", "value": None},
                {"color": "orange", "value": threshold},
            ],
        },
        "custom": {"thresholdsStyle": {"mode": "line"}},
    }
    for override, color in zip(
        p["fieldConfig"]["overrides"], ["purple", "green", "light-blue"], strict=False
    ):
        override["properties"].append(
            {"id": "color", "value": {"mode": "fixed", "fixedColor": color}}
        )
    return p


def sort_node_series(p):
    targets = p.get("targets", [])
    node_targets = []
    for t in targets:
        m = re.fullmatch(
            r"\{\{(node_name|instance|node)\}\}(.*)", t.get("legendFormat", "")
        )
        if m:
            node_targets.append((t, *m.groups()))
    if not node_targets:
        return
    if "tooltip" in p["options"]:
        p["options"]["tooltip"]["sort"] = "none"
    labels = {label for _, label, _ in node_targets}
    if len(node_targets) > 1 and len(node_targets) == len(targets) and len(labels) == 1:
        # Sort the combined vector so a node's receive/send lines stay together.
        label = labels.pop()
        series = ", ".join(
            f'label_set(({t["expr"]}), "node_series", {json.dumps(suffix, ensure_ascii=False)})'
            for t, _, suffix in node_targets
        )
        joined = f'label_join(union({series}), "node_legend", "", "{label}", "node_series")'
        p["targets"] = [
            dict(
                targets[0],
                expr=f'sort_by_label({joined}, "{label}", "node_series")',
                legendFormat="{{node_legend}}",
            )
        ]
    else:
        for t, label, _ in node_targets:
            t["expr"] = f'sort_by_label(({t["expr"]}), "{label}")'


def dump(name, dashboard, probe=False, node_var=NODE_VAR):
    for p in dashboard["panels"]:
        sort_node_series(p)
        for t in p.get("targets", []):
            t["expr"] = scoped(t["expr"])
            if probe:
                t["expr"] = probe_scoped(t["expr"])
    dashboard["templating"] = {"list": [node_var] + ([PROBE_VAR] if probe else [])}
    with open(f"{OUT}/{name}", "w", encoding="utf-8") as fh:
        json.dump(dashboard, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    ps = dashboard["panels"]
    print(
        f"{name}: панелей {len([p for p in ps if p['type'] != 'row'])},"
        f" рядов {len([p for p in ps if p['type'] == 'row'])}"
    )


LOSS_STEPS = [
    {"color": "green", "value": None},
    {"color": "yellow", "value": 5},
    {"color": "red", "value": 10},
]
BAD_IF_ANY = [{"color": "green", "value": None}, {"color": "red", "value": 1}]

# =========================================================================
# VPN: трафик и качество
# =========================================================================
panels = []
y = 0

# Per person and transport. A shared office IP maps to one "A, B" username,
# so a row is an address, not necessarily one human.
BY_WHO = "username, inbound"


def sent(w):
    return named(f"rate(vpn_client_tcp_sent_bytes_total[{w}])")


def retr(w):
    return named(f"rate(vpn_client_tcp_retrans_bytes_total[{w}])")


def active(w):
    return f"(sum by ({BY_WHO}) ({sent(w)}) > {ACTIVE_BPS})"


def loss(w):
    return (
        f"100 * sum by ({BY_WHO}) ({retr(w)}) / sum by ({BY_WHO}) ({sent(w)})"
        f" and {active(w)}"
    )


# --- Сводка -------------------------------------------------------------
panels.append(row(100, "Сводка", y))
y += 1
# Six columns, a pair of related tiles in each: what to compare sits one
# above the other.
today = stat(
    16,
    "Трафик за сегодня",
    20,
    y,
    4,
    3,
    [(f"sum({iface_bytes('$__range')})", "сегодня")],
    unit="decbytes",
    instant=True,
    desc="Все VPN-ноды, приём и отдача на интерфейсах, с полуночи по времени браузера.",
)
today["timeFrom"] = "now/d"
month_share = stat(
    17,
    "Худшая нода, % лимита месяца",
    20,
    y + 3,
    4,
    3,
    [(f"100 * max({iface_bytes('$__range')}) / {HOSTER_LIMIT:.0f}", "лимит")],
    unit="percent",
    decimals=0,
    steps=[
        {"color": "green", "value": None},
        {"color": "yellow", "value": 80},
        {"color": "red", "value": 100},
    ],
    instant=True,
    desc="Сколько от 1 ТБ хостера израсходовала с начала месяца самая загруженная нода.",
)
month_share["timeFrom"] = "now/M"
panels += [
    stat(
        1,
        "Пользователей онлайн",
        0,
        y,
        4,
        6,
        [
            (
                "sum(remnawave_node_online_users"
                " * on (node_uuid) group_left remnawave_node_basic_info)",
                "онлайн",
            )
        ],
        desc="По данным панели, со всех нод и всех транспортов, включая Hysteria2.",
    ),
    stat(
        2,
        "Трафик наружу",
        4,
        y,
        4,
        3,
        [(f"sum({vpn_nodes(EGRESS)})", "исходящий")],
        unit="Bps",
        desc="Сумма исходящего трафика всех VPN-нод на интерфейсах.",
    ),
    stat(
        8,
        "Трафик внутрь",
        4,
        y + 3,
        4,
        3,
        [(f"sum({vpn_nodes(INGRESS)})", "входящий")],
        unit="Bps",
        desc="Сумма входящего трафика всех VPN-нод на интерфейсах.",
    ),
    stat(
        3,
        "Худшая доля потерь, TCP",
        8,
        y,
        4,
        3,
        [(f"max({loss('10m')})", "потери")],
        unit="percent",
        steps=LOSS_STEPS,
        decimals=1,
        desc=f"Самый пострадавший клиент за 10 минут, среди тех, кому отдаётся больше "
        f"{ACTIVE_BPS // 1024} КиБ/с. Порог алерта — 10 %.",
    ),
    stat(
        9,
        "UDP сброшено нодами, в минуту",
        8,
        y + 3,
        4,
        3,
        [
            (
                "((sum(rate(hy2_drops_total[10m])) or vector(0))"
                f" + (sum({vpn_nodes('rate(node_netstat_Udp_RcvbufErrors[10m])')})"
                " or vector(0))) * 60",
                "датаграмм",
            )
        ],
        steps=[{"color": "green", "value": None}, {"color": "yellow", "value": 100}],
        desc="Ближайшее к «потерям» для Hysteria2, что видно с ноды: датаграммы, которые "
        "выбросило само ядро. Потери по пути не видны — QUIC их шифрует.",
    ),
    stat(
        4,
        "Повторов SYN в секунду",
        12,
        y,
        4,
        3,
        [
            (
                f"sum({vpn_nodes('rate(node_netstat_TcpExt_TCPSynRetrans[10m])')})",
                "SYN/с",
            )
        ],
        steps=[{"color": "green", "value": None}, {"color": "red", "value": 10}],
        desc="Клиенты не могут установить соединение. Порог алерта — 10/с.",
    ),
    stat(
        15,
        "Хостов пропало из России",
        12,
        y + 3,
        4,
        3,
        [
            (
                "count((max_over_time(vpn_probe_success_ratio[2h5m]) == 0"
                " and avg_over_time(vpn_probe_success_ratio[1d] offset 2h15m) > 0.5"
                " and on (instance) last_over_time(vpn_probe_direct_success[2h5m])"
                f" == 1){UNLESS_OFF})"
                " or vector(0)",
                "хостов",
            )
        ],
        steps=BAD_IF_ANY,
        instant=True,
        desc="Хосты подписки, которые из офиса работали, а теперь не проходят — то же "
        "условие, что у алерта ProtocolDeadFromRussia. Хосты, которые из офиса не "
        "проходят постоянно, сюда не попадают.",
    ),
    stat(
        7,
        "Алертов горит",
        16,
        y,
        4,
        3,
        [('count(ALERTS{alertstate="firing"}) or vector(0)', "алертов")],
        steps=BAD_IF_ANY,
        instant=True,
    ),
    stat(
        5,
        "Сборщиков не работает",
        16,
        y + 3,
        4,
        3,
        [
            (
                f"{nodes_without('xray_up')} + {nodes_without('hy2_collector_up')}",
                "сборщиков",
            )
        ],
        steps=BAD_IF_ANY,
        instant=True,
        desc="Экспорт счётчиков xray и eBPF по Hysteria2 на каждой ноде панели. Нода, которая "
        "перестала присылать метрики совсем, тоже считается. 0 — все живы.",
    ),
    today,
    month_share,
]
y += 6

# --- Кто сейчас ---------------------------------------------------------
panels.append(row(106, "Кто сейчас подключён", y))
y += 1
panels += [
    table(
        6,
        "Клиенты за последние 10 минут",
        0,
        y,
        24,
        8,
        [
            (
                f"sum by ({BY_WHO}) ({sent('10m')}) * 8 and {active('10m')}",
                "Отдача клиенту",
                "bps",
            ),
            (loss("10m"), "Потери", "percent"),
            (
                f"max by ({BY_WHO}) ({named('vpn_client_tcp_rtt_ms')}) and {active('10m')}",
                "RTT",
                "ms",
            ),
        ],
        desc=f"TCP-транспорты, клиенты с отдачей больше {ACTIVE_BPS // 1024} КиБ/с. Hysteria2 — "
        "в разделе ниже. Несколько имён через запятую — общий адрес (офис, NAT), а не "
        "несколько пострадавших. Потери до 5 % у российских провайдеров — фон.",
    ),
]
y += 8

# --- Трафик -------------------------------------------------------------
panels.append(row(101, "Трафик", y))
y += 1


# Traffic comes from the panel, not from xray's counters on the node: the panel
# reads those with reset every few seconds, so the node-side exporter sees
# only what piled up since the last reset — about a third of the real volume.
# The panel's totals update every two minutes, hence the 5m floor on these
# panels. "download" is towards the client (what we send), "upload" is what
# the client sends us.
RW_INBOUND = {
    "downlink": "remnawave_node_inbound_download_bytes",
    "uplink": "remnawave_node_inbound_upload_bytes",
}
TRAFFIC_STEP = "5m"


def by_tag(direction):
    return (
        "sum by (tag) ("
        + base_tag(
            f'rate({RW_INBOUND[direction]}{{tag!="REMNAWAVE_API_INBOUND"}}'
            f"[$__rate_interval]) {RW_NODE}"
        )
        + ")"
    )


def by_node(direction):
    return (
        f"sum by (node_name) (rate({RW_INBOUND[direction]}[$__rate_interval])"
        f" {RW_NODE})"
    )


# Per user the panel keeps only one total, both directions together.
def by_user():
    return named_user(
        "sum by (user) (rate(vpn_user_traffic_bytes_total[$__rate_interval])) > 0"
    )


MIRROR_NOTE = "Отдача клиентам — вверх от нуля, приём от клиентов — вниз."
panels += [
    mirrored(
        panel(
            10,
            "По транспортам",
            0,
            y,
            8,
            8,
            [
                (by_tag("downlink"), "{{tag}}"),
                (by_tag("uplink"), "{{tag}}" + RX),
            ],
            unit="Bps",
            stack=True,
            interval=TRAFFIC_STEP,
            desc=f"{MIRROR_NOTE} Счётчики панели по инбаундам, копии инбаундов "
            "выделенных нод сложены с общими. Полезная нагрузка без заголовков: на "
            "интерфейсе ноды байтов примерно вдвое больше — каждый байт входит из "
            "интернета и выходит к клиенту.",
        )
    ),
    mirrored(
        panel(
            12,
            "По нодам",
            8,
            y,
            8,
            8,
            [
                (by_node("downlink"), "{{node_name}}"),
                (by_node("uplink"), "{{node_name}}" + RX),
            ],
            unit="Bps",
            stack=True,
            interval=TRAFFIC_STEP,
            desc=f"{MIRROR_NOTE} Счётчики панели, как в «По транспортам».",
        )
    ),
    panel(
        11,
        "По пользователям",
        16,
        y,
        8,
        8,
        [(by_user(), "{{username}}")],
        unit="Bps",
        stack=True,
        interval=TRAFFIC_STEP,
        desc="Отдача и приём вместе: панель хранит по человеку только общий счётчик. "
        "Все ноды сразу, фильтр Node сюда не действует.",
    ),
]
y += 8

# Rates above answer "how fast right now"; people think in "how much did it
# take", so the same counters again as a volume per fixed hour. The hour is
# fixed (not $__interval) so a bar means the same thing at any zoom.
HOUR = "[1h] offset -1h"
panels += [
    panel(
        18,
        "Объём за час, по нодам",
        0,
        y,
        12,
        8,
        [
            (
                f"sum by (node_name) ((increase({RW_INBOUND['downlink']}{HOUR})"
                f" + increase({RW_INBOUND['uplink']}{HOUR})) {RW_NODE})",
                "{{node_name}}",
            )
        ],
        unit="decbytes",
        stack=True,
        bars=True,
        interval="1h",
        calcs=("sum",),
        desc="Отдача и приём вместе, счётчики панели (только xray: без Hysteria2 и "
        "AmneziaWG). Столбец подписан началом часа; в легенде сумма за период.",
    ),
    panel(
        19,
        "Объём за час, по людям",
        12,
        y,
        12,
        8,
        [
            (
                named_user(
                    f"sum by (user) (increase(vpn_user_traffic_bytes_total{HOUR})) > 0"
                ),
                "{{username}}",
            )
        ],
        unit="decbytes",
        stack=True,
        bars=True,
        interval="1h",
        calcs=("sum",),
        desc="Отдача и приём вместе, все ноды; счётчик панели по человеку. "
        "Столбец подписан началом часа. Фильтр Node сюда не действует.",
    ),
]
y += 8

# --- По людям за интервал -------------------------------------------------
# Bars per person per bucket answer "was it bad for someone" without the
# per-IP noise of the live graphs; the bucket follows the chosen range.
panels.append(row(107, "По людям за интервал", y))
y += 1


def user_bytes():
    return named_user(
        f"sum by (user) (increase(vpn_user_traffic_bytes_total{BUCKET})) > 1e6"
    )


def client_bytes(metric):
    return f"sum by (username) ({named(f'increase({metric}{BUCKET})')})"


# A share needs volume behind it: on average 2 KiB/s over the bucket, i.e.
# about 180 MB a day or 600 KB in 5 minutes.
LOSS_FLOOR = "2048 * $__interval_ms / 1000"
BUCKET_NOTE = (
    "Ширина столбца зависит от выбранного периода: на 6 часах около 5 минут, на неделе "
    "около 2 часов. Столбец подписан началом своего интервала."
)
panels += [
    bucketed(
        panel(
            13,
            "Трафик по людям",
            0,
            y,
            12,
            8,
            [(user_bytes(), "{{username}}")],
            unit="bytes",
            stack=True,
            bars=True,
            interval="5m",
            calcs=("sum",),
            desc="Отдача и приём вместе, все ноды и транспорты, включая Hysteria2; "
            f"счётчик панели. {BUCKET_NOTE} В легенде сумма за период.",
        )
    ),
    bucketed(
        panel(
            14,
            "Потери по людям",
            12,
            y,
            12,
            8,
            [
                (
                    f"100 * {client_bytes('vpn_client_tcp_retrans_bytes_total')}"
                    f" / {client_bytes('vpn_client_tcp_sent_bytes_total')}"
                    f" and {client_bytes('vpn_client_tcp_sent_bytes_total')}"
                    f" > {LOSS_FLOOR}",
                    "{{username}}",
                )
            ],
            unit="percent",
            bars=True,
            interval="5m",
            calcs=("mean", "max"),
            decimals=1,
            desc="Доля повторно отправленных байтов за интервал, TCP-транспорты, только "
            f"при отдаче в среднем больше 2 КиБ/с. {BUCKET_NOTE}",
        )
    ),
]
y += 8

# --- Качество -----------------------------------------------------------
panels.append(row(102, "TCP-транспорты (Vision, gRPC, XHTTP): качество по клиентам", y))
y += 1
panels += [
    panel(
        20,
        "Доля потерь",
        0,
        y,
        12,
        8,
        [(loss("$__rate_interval"), "{{username}} · {{inbound}}")],
        unit="percent",
        interval="5m",
        decimals=1,
        desc=f"Повторно отправленные байты к отправленным, по человеку и транспорту, только при "
        f"отдаче больше {ACTIVE_BPS // 1024} КиБ/с. Окно не короче 5 минут.",
    ),
    panel(
        21,
        "RTT",
        12,
        y,
        12,
        8,
        [
            (
                f"max by ({BY_WHO}) ({named('vpn_client_tcp_rtt_ms')}) and {active('$__rate_interval')}",
                "{{username}} · {{inbound}}",
            )
        ],
        unit="ms",
        interval="5m",
        desc="Сглаженный RTT ядра от ноды до клиента, худший сокет. Рост без роста потерь — "
        "очередь на пути.",
    ),
]
y += 8

# --- Hysteria2 ----------------------------------------------------------
panels.append(row(103, "Hysteria2 (UDP, eBPF)", y))
y += 1


def hy2_by_user(metric):
    return f"sum by (username) ({named(f'rate({metric}[$__rate_interval])')}) * 8 > 0"


panels += [
    mirrored(
        panel(
            30,
            "Hysteria2 по нодам",
            0,
            y,
            12,
            8,
            [
                (
                    "sum by (instance) (rate(hy2_tx_bytes_total[$__rate_interval])) * 8",
                    "{{instance}}",
                ),
                (
                    "sum by (instance) (rate(hy2_rx_bytes_total[$__rate_interval])) * 8",
                    "{{instance}}" + RX,
                ),
            ],
            unit="bps",
            desc=f"{MIRROR_NOTE} Для UDP ядро не хранит состояния потока, поэтому данные "
            "снимаются пробами eBPF на udp_queue_rcv_one_skb и udp_send_skb.",
        )
    ),
    mirrored(
        panel(
            32,
            "Hysteria2 по людям",
            12,
            y,
            8,
            8,
            [
                (hy2_by_user("hy2_tx_bytes_total"), "{{username}}"),
                (hy2_by_user("hy2_rx_bytes_total"), "{{username}}" + RX),
            ],
            unit="bps",
            stack=True,
            desc=MIRROR_NOTE,
        ),
        hide_legend=True,
    ),
    stat(
        31,
        "Отброшено датаграмм за период",
        20,
        y,
        4,
        8,
        [("sum(increase(hy2_drops_total[$__range])) or vector(0)", "датаграмм")],
        steps=[{"color": "green", "value": None}, {"color": "yellow", "value": 100}],
        instant=True,
        desc="Причину ядро отдаёт само: фильтр, нет сокета, переполнение очереди.",
    ),
]
y += 8

# --- Восстановление TCP -------------------------------------------------
panels.append(row(104, "Как ядро справляется с потерями", y))
y += 1
panels += [
    panel(
        40,
        "Доля лишних и потерянных повторов",
        0,
        y,
        24,
        8,
        [
            # The denominator comes from the same nstat read as the numerator
            # (nstat-extra.py), not from node-exporter: see the note there.
            # The kernel marks a retransmit lost or reported as duplicate up
            # to an RTO after sending it, so with a handful of retransmits
            # per hour the share still jumps past 100 %; below 1000 it is
            # noise and is not drawn.
            (
                vpn_nodes(
                    "100 * rate(node_tcp_dsack_received_total[1h])"
                    " / rate(node_tcp_retrans_segs_total[1h])"
                    f" and {RETRANS_ENOUGH}"
                ),
                "{{instance}} · повтор был лишним",
            ),
            (
                vpn_nodes(
                    "100 * rate(node_tcp_lost_retransmit_total[1h])"
                    " / rate(node_tcp_retrans_segs_total[1h])"
                    f" and {RETRANS_ENOUGH}"
                ),
                "{{instance}} · потерялся сам повтор",
            ),
        ],
        unit="percent",
        decimals=1,
        desc="Доля от всех повторов ноды за час. Первая линия — насколько TCP ошибается, "
        "принимая задержку за потерю; вторая — признак тяжёлых потерь на пути. "
        "Рисуется, только когда повторов за час больше тысячи: на меньшем числе "
        "доля скачет и ничего не значит. Первая линия выше 100 % — клиенты получили "
        "больше дубликатов, чем мы повторили: пакеты дублирует сам путь (переупорядочивание, "
        "сеть провайдера), а не наш TCP. Вреда нет, клиент выбрасывает копии.",
    ),
]
y += 8

# --- Из России ----------------------------------------------------------
# roles/vpn_probe on the office testbed: every subscription host, the way a
# user connects, every 10 minutes. 24 hosts in one timeline were unreadable,
# so the same data is cut three ways: now as a transport x node grid, and over
# time per node and per transport.
# One row per probe: All shows the office and the home path one under the
# other, with the same panels.
panels.append(dict(row(108, "Из России — проба $probe", y), repeat="probe"))
y += 1
# The timer fires every 10 minutes at :05, so a 10m window holds exactly one
# run; a gap means the probe really did not run. Runs that could not be
# delivered at once arrive later with their own timestamps.
PROBE_STEP = "10m"
PROBE_OK = f"avg_over_time(vpn_probe_success_ratio{BUCKET}){UNLESS_OFF}"


# Before the 10-minute schedule the probe ran once an hour, so older history has
# one point an hour: bridging 70 minutes joins those into one line instead of
# a dash per hour. A pause longer than that still shows as a gap.
PROBE_GAP_MS = 70 * 60 * 1000


def hourly(p):
    """One point a run: draw the points and join them across the old hourly gaps."""
    p["fieldConfig"]["defaults"]["custom"].update(
        {"showPoints": "always", "pointSize": 4, "spanNulls": PROBE_GAP_MS}
    )
    return p


def joined(p):
    """State timeline: connect the points so hourly history is not dashes."""
    p["fieldConfig"]["defaults"].setdefault("custom", {})["spanNulls"] = PROBE_GAP_MS
    return p


def probe_by(label, metric):
    return f"avg by ({label}) (avg_over_time({metric}{BUCKET}){UNLESS_OFF})"


probe_now = {
    "id": 64,
    "type": "table",
    "title": "Сейчас: транспорт × нода",
    "description": "Последний прогон пробы: серое «Отключена» — нода административно "
    "выключена в панели и не проверяется. Включённая, но недоступная нода остаётся "
    "красной. Пусто — хоста нет в подписке. При сбое API используется последнее "
    "известное состояние; свежесть показана ниже.",
    "datasource": DS,
    "gridPos": {"x": 0, "y": y, "w": 10, "h": 9},
    "fieldConfig": {
        "defaults": {
            "unit": "percentunit",
            "decimals": 0,
            "mappings": OFF_MAPPING,
            "custom": {
                "align": "center",
                "cellOptions": {"type": "color-background"},
                "minWidth": 76,
            },
            "color": {"mode": "thresholds"},
            "thresholds": {
                "mode": "absolute",
                "steps": [
                    {"color": "red", "value": None},
                    {"color": "yellow", "value": 0.5},
                    {"color": "green", "value": 0.99},
                ],
            },
        },
        "overrides": [
            {
                "matcher": {"id": "byRegexp", "options": "^transport"},
                "properties": [
                    {"id": "displayName", "value": "Протокол"},
                    {"id": "custom.width", "value": 160},
                    {"id": "custom.align", "value": "left"},
                    {"id": "custom.cellOptions", "value": {"type": "auto"}},
                ],
            }
        ],
    },
    "options": {
        "showHeader": True,
        "cellHeight": "sm",
        "frozenColumns": {"left": 1},
    },
    "targets": [
        {
            "datasource": DS,
            "expr": "max by (transport, node) "
            f"((last_over_time(vpn_probe_success_ratio[15m]){UNLESS_OFF})"
            f" or (({PROBE_OFF}) - 1))",
            "refId": "A",
            "instant": True,
            "range": False,
            "format": "table",
        }
    ],
    # The backend answers one frame per series with node and transport as
    # labels; they become columns of one table before the matrix is built.
    "transformations": [
        {"id": "labelsToFields", "options": {"mode": "columns"}},
        {"id": "merge", "options": {}},
        sort_rows("node"),
        {
            "id": "groupingToMatrix",
            "options": {
                "columnField": "node",
                "rowField": "transport",
                "valueField": "Value",
            },
        },
        # HHH-STO-04 -> STO-04: the header is no wider than the 100 % under it.
        {"id": "renameByRegex", "options": {"regex": "^HHH-(.*)$", "renamePattern": "$1"}},
        {"id": "renameByRegex", "options": {"regex": "^MIS-STO-01$", "renamePattern": "MIS"}},
    ],
}
panels += [
    probe_now,
    timeline(
        60,
        "По нодам",
        10,
        y,
        14,
        4,
        [(f"avg by (node) ({PROBE_OK}) or (max by (node) ({PROBE_OFF}) - 1)", "{{node}}")],
        interval=PROBE_STEP,
        mappings=OFF_MAPPING,
        desc="Средняя доля прошедших запросов по транспортам включённой ноды. Серое "
        "«Отключена» — административное отключение; отсутствие данных — проба не "
        "работала. Одна клетка — один прогон (10 минут) или среднее за шаг на "
        "длинном диапазоне. История до начала учёта административного "
        "состояния не пересчитывается.",
    ),
    timeline(
        63,
        "По транспортам",
        10,
        y + 4,
        14,
        5,
        [(f"avg by (transport) ({PROBE_OK})", "{{transport}}")],
        interval=PROBE_STEP,
        desc="Средняя доля прошедших запросов только по административно включённым "
        "нодам. Недоступные, но включённые ноды учитываются как сбой. Красное у всех "
        "при красном «прямой выход» — проблема офисного канала. Старые интервалы "
        "сохраняют состояние на тот момент.",
    ),
    timeline(
        61,
        "Прямой выход, подписка и состояние нод",
        0,
        y + 9,
        8,
        5,
        [
            (
                "max(min_over_time(vpn_probe_direct_success[$__interval] offset -$__interval))",
                "прямой выход",
            ),
            (
                "max(min_over_time(vpn_probe_subscription_success[$__interval] offset -$__interval))",
                "подписка",
            ),
            (
                "min(min_over_time(vpn_probe_admin_state_fresh[$__interval] offset -$__interval))",
                "состояние нод актуально",
            ),
        ],
        interval=PROBE_STEP,
    ),
    hourly(
        panel(
            62,
            "Время ответа через ноду",
            8,
            y + 9,
            8,
            5,
            [(probe_by("node", "vpn_probe_latency_seconds"), "{{node}}")],
            unit="s",
            interval=PROBE_STEP,
            calcs=("mean", "max"),
            desc="Медиана трёх запросов 204, среднее по транспортам; только прошедшие.",
        )
    ),
    timeline(
        65,
        "Передача 256 КБ",
        16,
        y + 9,
        8,
        5,
        [(probe_by("node", "vpn_probe_transfer_success"), "{{node}}")],
        interval=PROBE_STEP,
        desc="Доля хостов ноды, через которые 256 КБ дошли целиком. Фильтр в "
        "России иногда не рвёт соединение, а замораживает его после ~16 КБ: 204 "
        "проходит, а реальная загрузка висит. Пусто — 204 не прошёл, передачу "
        "не проверяли.",
    ),
]
for p in panels:
    if p["id"] in (60, 61, 63, 65):
        joined(p)
y += 14

# --- Доступность -------------------------------------------------------
# Gatus probes from the control plane in Sweden: TCP connect, ICMP and the
# panel's view of the node. It cannot see a protocol-level failure or the
# Russian path — that is what the probe from the office is for. Only the VPN
# checks live here; the rest of the services sit on Nodes · health.
panels.append(row(105, "Доступность (SLA)", y))
y += 1
VPN_CHECKS = 'group=~"vpn|vpn nodes"'
SLA_OK = (
    f'sum by (name) (increase(gatus_results_total{{{VPN_CHECKS}, success="true"}}'
    "[$__range]))"
)
SLA_ALL = f"sum by (name) (increase(gatus_results_total{{{VPN_CHECKS}}}[$__range]))"
GATUS_OK = "avg_over_time(gatus_results_endpoint_success{%s}[$__interval])"
NODE_CHECKS_OK = GATUS_OK % 'group="vpn nodes"'
PANEL_CHECKS_OK = GATUS_OK % 'group="vpn"'


def per_node(expr):
    """hhh-sto-03-icmp, -tcp and -panel become one node=hhh-sto-03."""
    return f'label_replace({expr}, "node", "$1", "name", "(hhh-[a-z]+-[0-9]+)-.*")'


panels += [
    stat(
        50,
        "Худшая доступность за период",
        0,
        y,
        4,
        6,
        [(f"min(100 * ({SLA_OK}) / ({SLA_ALL}))", "минимум")],
        unit="percent",
        decimals=2,
        instant=True,
        steps=[
            {"color": "red", "value": None},
            {"color": "yellow", "value": 99.5},
            {"color": "green", "value": 99.9},
        ],
        desc="Самая проблемная VPN-проверка gatus за выбранный период. Проверки идут из "
        "Швеции и видят только доступность адреса, а не работу протоколов из России.",
    ),
    timeline(
        51,
        "Проверки",
        4,
        y,
        20,
        6,
        [
            (f"min by (node) ({per_node(NODE_CHECKS_OK)})", "{{node}}"),
            (f"avg by (name) ({PANEL_CHECKS_OK})", "{{name}}"),
        ],
        interval="5m",
        desc="Нода — худшее из трёх её проверок: ping, TCP-подключение и связь с "
        "панелью. Зелёный — все прошли, жёлтый — часть, красный — большинство упало.",
    ),
    panel(
        52,
        "TCP-подключение к нодам",
        0,
        y + 6,
        12,
        7,
        [
            (
                per_node(
                    'max by (name) (gatus_results_duration_seconds{group="vpn nodes",'
                    ' type="TCP"}) and on (name) (gatus_results_endpoint_success == 1)'
                ),
                "{{node}}",
            )
        ],
        unit="s",
        calcs=("mean", "max"),
        desc="Время установки TCP-соединения из Швеции, только удачные проверки: "
        "неудачная рисовалась бы таймаутом в 10 с и сплющивала график.",
    ),
    panel(
        53,
        "Ответ панели и подписки",
        12,
        y + 6,
        12,
        7,
        [
            (
                'max by (name) (gatus_results_duration_seconds{group="vpn"})'
                " and on (name) (gatus_results_endpoint_success == 1)",
                "{{name}}",
            )
        ],
        unit="s",
        calcs=("mean", "max"),
        desc="Полный HTTP-запрос из Швеции, только удачные проверки. Рост до того, как "
        "проверка начнёт падать, — самый ранний признак беды.",
    ),
]
y += 13

traffic = {
    "uid": "vpn-traffic-quality",
    "title": "VPN · traffic & quality",
    "description": "Сводка, трафик по транспортам, нодам и людям, качество TCP и "
    "Hysteria2, проба из России, доступность VPN.",
    "tags": ["vpn", "traffic"],
    "timezone": "browser",
    "graphTooltip": 1,
    "schemaVersion": 39,
    "version": 3,
    "refresh": "1m",
    "time": {"from": "now-7d", "to": "now"},
    "editable": True,
    "panels": panels,
    "templating": {"list": []},
}
dump("network/vpn-traffic.json", traffic, probe=True)

# =========================================================================
# VPN: здоровье нод
# =========================================================================
NODE = "* on (node_uuid) group_left (node_name) remnawave_node_basic_info"
panels = [row(102, "Состояние и ресурсы нод", 0)]
y = 1
panels += [
    timeline(
        1,
        "Нода на связи с панелью",
        0,
        y,
        12,
        6,
        [(f"remnawave_node_status {NODE}", "{{node_name}}")],
        mappings=[
            {
                "type": "value",
                "options": {
                    "0": {"text": "нет связи", "color": "red"},
                    "1": {"text": "на связи", "color": "green"},
                },
            }
        ],
        desc="Видит ли панель агента ноды. Красный — панель не может раздать ноде конфиг.",
    ),
    panel(
        2,
        "Пользователей онлайн",
        12,
        y,
        12,
        6,
        [(f"remnawave_node_online_users {NODE}", "{{node_name}}")],
        calcs=("lastNotNull", "max"),
    ),
]
y += 6
panels += [
    panel(
        19,
        "Load average (5 мин)",
        0,
        y,
        12,
        7,
        [(f"remnawave_node_cpu_load_avg_5m {NODE}", "{{node_name}}")],
        decimals=2,
        minimum=0,
        desc="Среднее число задач, готовых к выполнению или ожидающих I/O. "
        "Для ориентира сравните с числом vCPU ноды: это не процент загрузки CPU.",
    ),
    panel(
        20,
        "Загрузка CPU",
        12,
        y,
        12,
        7,
        [
            (
                '100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[$__rate_interval])))'
                f' and on (instance) {label_instance("remnawave_node_basic_info")}',
                "{{instance}}",
            )
        ],
        unit="percent",
        decimals=1,
        minimum=0,
        desc="Доля времени вне idle, усреднённая по всем vCPU ноды. "
        "Включает время ожидания I/O (iowait) и гипервизора (steal).",
    ),
]
y += 7
cpu_count = stat(
    21,
    "Логические процессоры (vCPU)",
    16,
    y,
    8,
    7,
    [(f"remnawave_node_cpu_count {NODE}", "{{node_name}}")],
    decimals=0,
    instant=True,
    desc="Число логических процессоров каждой ноды на конец выбранного диапазона.",
)
cpu_count["options"].update({"colorMode": "none", "textMode": "value_and_name"})
panels += [
    panel(
        7,
        "Свободная память нод",
        0,
        y,
        16,
        7,
        [(f"remnawave_node_memory_free_bytes {NODE}", "{{node_name}}")],
        unit="bytes",
        calcs=("lastNotNull", "min"),
    ),
    cpu_count,
]
y += 7

panels.append(row(103, "Расход трафика", y))
y += 1

# HostHatch bills 1 TB a month per node and counts both directions on the
# VM's interface, so this is rx + tx on the real interfaces, not the panel's
# xray counter (which sees only the proxied payload, once). The panel's
# "relative time" now/M makes $__range the month so far in the browser's
# timezone; the hoster's month may start a few hours apart.
month = stat(
    9,
    "HostHatch · расход с начала месяца (приём + отдача)",
    0,
    y,
    12,
    7,
    [(iface_bytes("$__range", roster=CALENDAR_ROSTER), "{{instance}}")],
    unit="decbytes",
    steps=[
        {"color": "green", "value": None},
        {"color": "yellow", "value": 0.8 * HOSTER_LIMIT},
        {"color": "red", "value": HOSTER_LIMIT},
    ],
    instant=True,
    desc="Столько насчитает хостер: каждый байт на интерфейсе ВМ, в обе стороны. "
    "Лимит HostHatch — 1 ТБ в месяц на ноду: жёлтый с 800 ГБ, красный с 1 ТБ. "
    "Счётчик панели remnawave меньше: он видит только трафик xray.",
)
month["type"] = "bargauge"
month["timeFrom"] = "now/M"
month["fieldConfig"]["defaults"].update({"min": 0, "max": HOSTER_LIMIT})
month["options"] = {
    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
    "orientation": "horizontal",
    "displayMode": "gradient",
    "showUnfilled": True,
}
# Grafana aligns the 1d points to midnight in the dashboard timezone, and
# increase[1d] at a point looks back: the bar stamped 23.10 would be the whole
# of 22.10. offset -1d turns the window forward so each bar is its own day and
# today's bar is today so far.
daily = panel(
    10,
    "Расход трафика по дням (интерфейс, приём + отдача)",
    12,
    y,
    12,
    7,
    [(iface_bytes("1d", " offset -1d"), "{{instance}}")],
    unit="decbytes",
    bars=True,
    stack=True,
    interval="1d",
    calcs=("mean", "max", "sum"),
    desc="Календарные сутки в часовом поясе браузера; последний столбец — "
    "сегодня с полуночи. Ноды сложены друг на друга: высота столбца — весь "
    "трафик VPN за сутки, цвет — доля каждой ноды. Это объём на интерфейсах, "
    "а не расход квоты провайдера.",
)
daily["timeFrom"] = "30d"
panels += [month, daily]
y += 7
panels.append(
    mirrored(
        panel(
            6,
            "Трафик нод",
            0,
            y,
            24,
            7,
            [
                (f"remnawave_node_network_tx_bytes_per_sec {NODE}", "{{node_name}}"),
                (
                    f"remnawave_node_network_rx_bytes_per_sec {NODE}",
                    "{{node_name}}" + RX,
                ),
            ],
            unit="Bps",
            desc="Отдача — вверх от нуля, приём — вниз.",
        )
    )
)
y += 7

quota_steps = [
    {"color": "green", "value": None},
    {"color": "yellow", "value": 80},
    {"color": "red", "value": 100},
]
panels.append(row(105, f"Servury · {SERVURY_NODE} · 2 ТБ / 31 день", y))
y += 1
for pid, title, expr, unit, desc in (
    (
        23, "Учтённый трафик", "used", "decbytes",
        "Максимум из накопленных значений приёма и отдачи за весь период. "
        "Оценка по интерфейсу ВМ; пропуски измерений могут занизить расход.",
    ),
    (
        24, "Оплаченная квота", "allowance", "decbytes",
        "Доля от 2 ТБ за оплаченные дни текущего периода. "
        "Дата окончания оплаты задаётся по кабинету Servury.",
    ),
    (
        25, "Использовано", "100 * used / allowance", "percent",
        "Доля оплаченной квоты. После её исчерпания порт ограничен до 10 Мбит/с "
        "до сброса, без доплаты и отключения.",
    ),
    (
        26, "Следующий сброс · оценка", "period_end * 1000", "dateTimeAsIso",
        "Окно длится 31 день. За начало взят первый запуск ВМ; "
        "в кабинете Servury время может отличаться. Продление не сбрасывает расход.",
    ),
):
    p = stat(
        pid,
        title,
        (pid - 23) * 6,
        y,
        6,
        4,
        [(servury_query(expr, SERVURY_WINDOW_START, SERVURY_PAID_UNTIL), "")],
        unit=unit,
        steps=quota_steps if pid == 25 else None,
        instant=True,
        desc=desc,
        mappings=[{
            "type": "value",
            "options": {
                "-1": {"text": "Нет даты периода", "color": "gray"},
                "-2": {"text": "Нет данных", "color": "gray"},
            },
        }],
    )
    p["options"]["colorMode"] = "value" if pid == 25 else "none"
    panels.append(p)
y += 4

panels.append(row(101, "HostHatch · утилизация квоты", y))
y += 1
coverage_steps = [
    {"color": "red", "value": None},
    {"color": "yellow", "value": 95},
    {"color": "green", "value": 99.9},
]
quota_average = stat(
    14,
    "Средняя утилизация пула",
    0,
    y,
    4,
    10,
    [(quota_query("(pool_usage(previous_cutoff) + pool_usage(cutoff)) / 2"), "")],
    unit="percent",
    steps=quota_steps,
    decimals=1,
    instant=True,
    desc="Учтённый трафик / суммарная квота выбранных нод за два закрытых "
    "месяца UTC. Если покрытие неполное, это нижняя оценка.",
)
quota_average["options"].update({"colorMode": "value", "textMode": "value"})
quota_average["fieldConfig"]["defaults"]["noValue"] = "Нет данных"
panels.append(quota_average)

quota_desc = (
    "Два закрытых календарных месяца UTC, независимо от диапазона дашборда. "
    "Линия — 100 % квоты. Звёздочка означает покрытие ниже 95 % хотя бы в одном "
    "месяце: расход может быть выше. Нет измерений — нет столбца."
)
for pid, title, x, width, measure, desc in (
    (
        12,
        "Утилизация по месяцам и средняя",
        4,
        12,
        "node_usage",
        "Приём + отдача на внешнем интерфейсе каждой ноды. Квота — 1 ТБ в месяц.",
    ),
    (
        18,
        "Весь пул · утилизация",
        16,
        8,
        "pool_usage",
        "Суммарный расход выбранных нод относительно их суммарной квоты.",
    ),
):
    earlier = f"{measure}(previous_cutoff)"
    recent = f"{measure}(cutoff)"
    columns = []
    for expr, header in (
        (earlier, "Позапрошлый месяц"),
        (recent, "Прошлый месяц"),
        (f"({earlier} + {recent}) / 2", "Средняя за два месяца"),
    ):
        if measure == "pool_usage":
            expr = f'label_set({expr}, "node_name", "Весь пул")'
        columns.append((quota_query(f"mark_partial({expr})"), header, "percent"))
    quota = quota_bars(
        table(pid, title, x, y, width, 10, columns, desc=f"{desc} {quota_desc}"),
        "vertical",
        100,
    )
    quota["fieldConfig"]["defaults"]["min"] = 0
    quota["fieldConfig"]["defaults"]["custom"]["axisSoftMax"] = 125
    sort_node_rows(quota)
    if measure == "pool_usage":
        quota["options"]["groupWidth"] = 0.95
    panels.append(quota)
y += 10
headroom = quota_bars(
    table(
        17,
        "Запас квоты и перерасход",
        0,
        y,
        15,
        9,
        [
            (
                quota_query("mark_partial(headroom(previous_cutoff))"),
                "Позапрошлый месяц",
                "suffix: ГБ",
            ),
            (
                quota_query("mark_partial(headroom(cutoff))"),
                "Прошлый месяц",
                "suffix: ГБ",
            ),
        ],
        desc="Положительные ГБ — остаток квоты, отрицательные — перерасход. "
        "У пула своя суммарная квота: свободный объём на одной ноде не отменяет "
        "перерасход на другой. У нод со звёздочкой запас может быть переоценён "
        "в месяц с неполным покрытием.",
    ),
    "horizontal",
    0,
)
for override in headroom["fieldConfig"]["overrides"]:
    next(p for p in override["properties"] if p["id"] == "decimals")["value"] = 0
coverage = table(
    13,
    "Покрытие измерений",
    15,
    y,
    9,
    9,
    [
        (quota_query("coverage(previous_cutoff)"), "Позапрошлый месяц", "percent"),
        (quota_query("coverage(cutoff)"), "Прошлый месяц", "percent"),
    ],
    desc="Доля полученных измерений RX и TX от ожидаемых каждые 15 секунд. "
    "Для пула показывается худшее покрытие среди выбранных нод. "
    "0 % означает, что измерений нет, а не что трафика не было.",
)
for override in coverage["fieldConfig"]["overrides"]:
    override["properties"] += [
        {"id": "custom.cellOptions", "value": {"type": "color-background"}},
        {"id": "color", "value": {"mode": "thresholds"}},
        {
            "id": "thresholds",
            "value": {"mode": "absolute", "steps": coverage_steps},
        },
    ]
for p in (headroom, coverage):
    sort_node_rows(p)
panels += [headroom, coverage]
y += 9

panels.append(row(104, "HostHatch · прогноз на текущий месяц", y))
y += 1
forecast = table(
    22,
    "Трафик и утилизация к концу месяца",
    0,
    y,
    24,
    7,
    [
        (quota_forecast_query("used_gb"), "Факт, ГБ", "none"),
        (quota_forecast_query("quota_pct(used_gb)"), "Факт, % квоты", "percent"),
        (quota_forecast_query("forecast_gb"), "Прогноз, ГБ", "none"),
        (quota_forecast_query("quota_pct(forecast_gb)"), "Прогноз, % квоты", "percent"),
        (quota_forecast_query("coverage"), "Покрытие", "percent"),
    ],
    desc="Факт — приём и отдача за завершённые сутки текущего месяца UTC. "
    "Прогноз добавляет к факту среднесуточный расход на оставшиеся дни. "
    "Пока в текущем месяце меньше семи полных суток, темп дополняет конец прошлого "
    "месяца: берутся сутки с покрытием от 95 % из последних семи. "
    "Нужно не меньше трёх суток для расчёта темпа и покрытие от 95 % за завершённые "
    "сутки текущего месяца. При пропусках факт — нижняя оценка. Квота — 1 ТБ на ноду. "
    "Выбранный диапазон дашборда не влияет на расчёт.",
)
forecast["fieldConfig"]["defaults"]["noValue"] = "—"
for index, steps in ((3, quota_steps), (4, coverage_steps)):
    forecast["fieldConfig"]["overrides"][index]["properties"] += [
        {"id": "custom.cellOptions", "value": {"type": "color-background"}},
        {"id": "color", "value": {"mode": "thresholds"}},
        {"id": "thresholds", "value": {"mode": "absolute", "steps": steps}},
    ]
sort_node_rows(forecast)
panels.append(forecast)
y += 7

panels.append(row(100, "Инфраструктура", y))
y += 1
panels += [
    timeline(
        11,
        "Сервисы (gatus из Швеции)",
        0,
        y,
        12,
        7,
        [
            (
                "avg by (name) (avg_over_time(gatus_results_endpoint_success"
                '{group!~"vpn.*"}[$__interval]))',
                "{{name}}",
            )
        ],
        interval="5m",
        desc="Проверки всего, кроме VPN: VPN-проверки — на дашборде VPN · traffic & "
        "quality. Зелёный — все прошли, жёлтый — часть, красный — большинство упало.",
    ),
    panel(
        8,
        "Дней до истечения сертификатов",
        12,
        y,
        12,
        7,
        [("gatus_results_certificate_expiration_seconds / 86400", "{{name}}")],
        unit="d",
        calcs=("lastNotNull", "min"),
        desc="Let's Encrypt обновляет за 30 дней до конца. Линия ниже 20 — обновление не отработало.",
    ),
]
y += 7

dump(
    "ops/remnawave-health.json",
    {
        "uid": "remnawave-health",
        "title": "Nodes · health",
        "description": "Состояние нод, онлайн, нагрузка CPU и память, расход трафика, "
        "утилизация и прогноз месячной квоты, сервисы и сертификаты.",
        "tags": ["vpn", "remnawave"],
        "timezone": "browser",
        "graphTooltip": 1,
        "schemaVersion": 39,
        "version": 12,
        "refresh": "1m",
        "time": {"from": "now-7d", "to": "now"},
        "editable": True,
        "panels": panels,
        "templating": {"list": []},
    },
    # All must include nodes whose xray_up series has gone stale.
    node_var={**NODE_VAR, "allValue": ".*"},
)
