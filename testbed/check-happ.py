import argparse
import base64
import json
import os
import subprocess
import sys
import urllib.request


CLIENTS = {
    "Android": ("4.8.0", "4.11.2", "4.13.0", "4.14.0"),
    "iOS": ("6.5.0",),
    "macOS": ("6.5.0",),
    "Windows": ("4.8.0",),
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def require(condition, reason):
    if not condition:
        sys.exit(reason)


def fetch(url, platform, version):
    request = urllib.request.Request(
        url, headers={"User-Agent": f"Happ/{version}", "X-Device-OS": platform}
    )
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(request, timeout=15) as response:
        (link,) = response.headers.get_all("routing", [])
        prefix = "happ://routing/onadd/"
        require(
            response.status == 200 and link.startswith(prefix), "Bad routing header"
        )
        profile = json.loads(base64.b64decode(link[len(prefix) :] + "==="))
        body = response.read(8 * 1024 * 1024)
    if platform == "Android":
        return profile, json.loads(body)
    links = base64.b64decode(body + b"===").decode().splitlines()
    require(
        all(link.startswith(("vless://", "hy2://", "hysteria2://")) for link in links),
        "Unexpected subscription format",
    )
    return profile, links


def check_android(row, profile):
    routing = row["routing"]
    require(routing["domainStrategy"] == "IPIfNonMatch", "Android domain strategy")
    dns, block, vpn, blocked, direct, domestic = routing["rules"]
    require(
        dns["outboundTag"] == "dns-out"
        and dns["port"] == "53"
        and dns["network"] == "tcp,udp"
        and set(dns["inboundTag"]) == {"socks", "http"},
        "DNS interception",
    )
    local = ["geoip:private", "100.64.0.0/10", "fd7a:115c:a1e0::/48"]
    for rule, tag, field, expected in (
        (block, "block", "domain", profile["BlockSites"]),
        (vpn, "proxy", "domain", profile["ProxySites"]),
        (blocked, "proxy", "ip", profile["ProxyIp"]),
        (direct, "direct", "domain", [*profile["DirectSites"], "geosite:private"]),
        (domestic, "direct", "ip", profile["DirectIp"] + local),
    ):
        require(
            rule["outboundTag"] == tag and set(rule[field]) == set(expected),
            f"Android {tag} {field} rules diverged from routing header",
        )
    proxy = row["outbounds"][0]
    require(proxy["tag"] == "proxy", "First outbound must be proxy")
    stream = proxy["streamSettings"]
    if stream["network"] in ("xhttp", "grpc"):
        require(stream["sockopt"]["tcpUserTimeout"] == 5000, "TCP user timeout")
    (out,) = (o for o in row["outbounds"] if o["tag"] == "dns-out")
    queries = [{"qType": "1,28", "action": "hijack"}, {"action": "direct"}]
    require(
        out["protocol"] == "dns"
        and "proxySettings" not in out
        and out["streamSettings"]["sockopt"]["dialerProxy"] == "proxy"
        and out["settings"] == {"rules": queries},
        "DNS proxy and query policy",
    )
    first = row["dns"]["servers"][0]
    require(
        row["fakedns"]
        and first["address"] == "fakedns"
        and set(first["domains"]) == set(profile["DirectSites"] + profile["ProxySites"])
        and {i["tag"] for i in row["inbounds"]} == {"socks", "http"}
        and all("fakedns" in i["sniffing"]["destOverride"] for i in row["inbounds"]),
        "FakeDNS policy",
    )


def main():
    parser = argparse.ArgumentParser(
        description="Check live Happ responses on a trusted testbed"
    )
    parser.add_argument("cores", nargs="+", help="Trusted Xray executables")
    cores = parser.parse_args().cores
    url = os.environ.pop("VPN_PROBE_SUBSCRIPTION_URL")
    require(url.startswith("https://"), "HTTPS subscription required")
    configs = set()
    profile = None
    for platform, versions in CLIENTS.items():
        for version in versions:
            print(f"Checking {platform} {version}", flush=True)
            header, rows = fetch(url, platform, version)
            if profile is None:
                profile = header
                count = len(rows)
                require(
                    header["FakeDns"]
                    and header["GlobalProxy"]
                    and header["RouteOrder"] == "block-proxy-direct"
                    and header["DomainStrategy"] == "IPIfNonMatch"
                    and header["ProxyIp"] == ["geoip:ru-blocked"]
                    and header["DirectIp"] == ["geoip:ru"]
                    and header["BlockSites"] == ["geosite:category-ads"],
                    "Unexpected Happ routing policy",
                )
            require(profile == header and rows, "Inconsistent header or empty response")
            require(len(rows) == count, "Client response counts differ")
            if platform == "Android":
                for row in rows:
                    check_android(row, profile)
                    configs.add(json.dumps(row, sort_keys=True).encode())
    require(configs, "Missing Android configurations")
    for core in cores:
        version = subprocess.check_output(
            [core, "version"], stderr=subprocess.DEVNULL, timeout=5
        )
        print(f"Checking Xray {version.split()[1].decode()}", flush=True)
        passed = 0
        for config in configs:
            test = subprocess.run(
                [core, "run", "-test", "-c", "stdin:"],
                input=config,
                capture_output=True,
                timeout=15,
            )
            passed += int(
                test.returncode == 0
                and b"Configuration OK" in test.stdout + test.stderr
            )
        print(f"Accepted {passed}/{len(configs)}")
        require(passed == len(configs), "Xray rejected live Android configs")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Happ check failed: {type(error).__name__}")
