import sys
from ipaddress import ip_network
from pathlib import Path

import proto
from netaddr import IPSet


class CIDR(proto.Message):
    ip = proto.Field(proto.BYTES, number=1)
    prefix = proto.Field(proto.UINT32, number=2)


class GeoIP(proto.Message):
    code = proto.Field(proto.STRING, number=1)
    cidr = proto.RepeatedField(CIDR, number=2)
    reverse_match = proto.Field(proto.BOOL, number=3)


class GeoIPList(proto.Message):
    entry = proto.RepeatedField(GeoIP, number=1)


def networks(data, code):
    (section,) = (item for item in data.entry if item.code.lower() == code)
    if section.reverse_match or not section.cidr:
        raise ValueError(f"Expected a non-empty, positive {code} section")
    return IPSet(
        str(ip_network((row.ip, row.prefix), strict=False)) for row in section.cidr
    )


def main(path):
    data = GeoIPList.deserialize(path.read_bytes())
    direct = networks(data, "ru")
    proxy = networks(data, "ru-blocked")
    overlap = direct & proxy
    print(
        f"geoip:ru-blocked ∩ geoip:ru: {overlap.size:,} addresses in {len(overlap.iter_cidrs())} CIDRs"
    )
    print("Keep geoip:ru-blocked (PROXY) before geoip:ru (DIRECT).")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
