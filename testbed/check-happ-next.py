import json
import subprocess
import sys
import uuid


def check(core, settings):
    config = {
        "outbounds": [
            {"tag": "proxy", "protocol": "vless", "settings": settings},
            {
                "tag": "dns-out",
                "protocol": "dns",
                "streamSettings": {"sockopt": {"dialerProxy": "proxy"}},
                "settings": {
                    "rules": [
                        {"qType": "1,28", "action": "hijack"},
                        {"action": "direct"},
                    ]
                },
            },
        ]
    }
    test = subprocess.run(
        [core, "run", "-test", "-c", "stdin:"],
        input=json.dumps(config).encode(),
        capture_output=True,
        timeout=15,
    )
    output = test.stdout + test.stderr
    if test.returncode == 0 and b"Configuration OK" in output:
        return True
    if b"vnext" in output and b"removed" in output:
        return False
    sys.exit("Unexpected Xray config rejection")


def main(stable, upstream):
    endpoint = {"address": "127.0.0.1", "port": 443}
    user = {"id": str(uuid.uuid4()), "encryption": "none", "flow": ""}
    nested = {"vnext": [{**endpoint, "users": [user]}]}
    for name, core in (("stable", stable), ("main", upstream)):
        if not check(core, {**endpoint, **user}):
            sys.exit(f"{name} rejected flat VLESS")
        print(f"{name}: flat VLESS and DNS rules accepted")
        if check(core, nested):
            print(f"{name}: nested VLESS accepted")
        elif name == "stable":
            sys.exit("Stable Xray no longer accepts Remnawave 3.4.11 VLESS")
        else:
            print("::warning::Xray main rejects Remnawave 3.4.11 VLESS (vnext)")


if __name__ == "__main__":
    main(*sys.argv[1:])
