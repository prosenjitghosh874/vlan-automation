"""
vlan_parsers.py  -  Ansible filter plugin for VLAN lifecycle validation.

Parses the *show* output collected by the vlan_validate role and turns it into
structured facts plus pass/fail assertions. The platform divergence between
classic IOS / IOS-XE and NX-OS is handled explicitly, in the same spirit as the
NX-OS vs IOS counter-regex handling used in the link-flap automation.

All filters are pure functions of their string/dict inputs so they can be unit
tested without a device.

Filters exposed:
    parse_vlan_brief       (text, os_type)            -> dict {vlan_id: {...}}
    parse_svi_state        (text, os_type)            -> dict
    parse_trunk_allowed    (text, os_type)            -> dict {iface: {allowed,active}}
    vlan_validation_report (facts, expected)          -> dict {passed, checks[]}
"""

import re


# --------------------------------------------------------------------------- #
# Canonical interface name
#   Cisco show output abbreviates (Gi1/0/3) while requesters may type the long
#   form (GigabitEthernet1/0/3). Normalise BOTH sides to one canonical short
#   form so validation lookups always match. Unknown types are returned as-is.
# --------------------------------------------------------------------------- #
_IFMAP = [
    # long / specific first
    ("twentyfivegig", "Twe"),
    ("tengig", "Te"), ("ten", "Te"),
    ("twogig", "Tw"),
    ("fortygig", "Fo"),
    ("fiftygig", "Fi"),
    ("hundredgig", "Hu"),
    ("gigabit", "Gi"), ("gig", "Gi"),
    ("fastethernet", "Fa"), ("fast", "Fa"),
    ("ethernet", "Eth"),
    ("port-channel", "Po"), ("portchannel", "Po"), ("port", "Po"),
    ("management", "Ma"), ("mgmt", "Ma"),
    ("loopback", "Lo"),
    ("vlan", "Vl"),
    ("tunnel", "Tu"),
    # short forms last
    ("twe", "Twe"), ("tw", "Tw"), ("te", "Te"), ("fo", "Fo"), ("fi", "Fi"),
    ("hu", "Hu"), ("gi", "Gi"), ("fa", "Fa"), ("eth", "Eth"), ("et", "Eth"),
    ("po", "Po"), ("ma", "Ma"), ("lo", "Lo"), ("vl", "Vl"), ("tu", "Tu"),
]


def canonical_ifname(name):
    """'GigabitEthernet1/0/3' / 'gi 1/0/3' / 'Gi1/0/3' -> 'Gi1/0/3'."""
    if not name:
        return name
    s = str(name).strip()
    m = re.match(r"^\s*([A-Za-z][A-Za-z\-]*?)\s*([0-9].*)$", s)
    if not m:
        return s
    alpha = m.group(1).lower()
    num = m.group(2).replace(" ", "")
    for prefix, canon in _IFMAP:
        if alpha.startswith(prefix):
            return canon + num
    return s


# --------------------------------------------------------------------------- #
# show vlan brief  /  show vlan
# --------------------------------------------------------------------------- #
def parse_vlan_brief(text, os_type="ios"):
    """
    Return {vlan_id(int): {"name": str, "status": str, "ports": [..]}}.

    IOS 'show vlan brief':
        120  NOIDA-USERS    active    Gi1/0/10, Gi1/0/48
    NX-OS 'show vlan brief' is column-compatible enough that one parser works,
    but NX-OS marks state as 'active' too while sub-states differ; we normalise.
    """
    text = text or ""
    result = {}
    line_re = re.compile(
        r"^\s*(?P<id>\d{1,4})\s+(?P<name>\S+)\s+(?P<status>active|act/lshut|"
        r"suspended|sup|shutdown|act/unsup)\b(?P<ports>.*)$"
    )
    for line in text.splitlines():
        m = line_re.match(line)
        if not m:
            continue
        vid = int(m.group("id"))
        ports = [p.strip() for p in m.group("ports").split(",") if p.strip()]
        result[vid] = {
            "name": m.group("name"),
            "status": _normalise_vlan_status(m.group("status")),
            "ports": ports,
        }
    return result


def _normalise_vlan_status(raw):
    raw = raw.lower()
    if raw.startswith("act"):
        # act/lshut and act/unsup are still 'active' L2 but flagged
        return "active" if raw == "active" else "active-flagged"
    if raw in ("suspended", "sup"):
        return "suspended"
    return "shutdown"


# --------------------------------------------------------------------------- #
# show interface vlan <id>   (+  show ip interface brief)
# --------------------------------------------------------------------------- #
def parse_svi_state(text, os_type="ios"):
    """
    Return {"line": str, "protocol": str, "ip": str|None, "mask": str|None,
            "admin_down": bool}.

    Handles both:
      IOS  : "Vlan120 is up, line protocol is up"
             "  Internet address is 10.20.4.1/24"   (XE) OR
             "  Internet address is 10.20.4.1, subnet mask 255.255.255.0" (older)
      NX-OS: "Vlan120 is up, line protocol is up"
             "  Internet Address is 10.20.4.1/24"
    """
    text = text or ""
    out = {"line": "unknown", "protocol": "unknown", "ip": None,
           "mask": None, "admin_down": False}

    m = re.search(r"Vlan\d+ is (?P<line>administratively down|up|down),"
                  r" line protocol is (?P<proto>up|down)", text, re.I)
    if m:
        line = m.group("line").lower()
        out["line"] = "down" if "down" in line else "up"
        out["admin_down"] = "administratively" in line
        out["protocol"] = m.group("proto").lower()

    # CIDR form (XE / NX-OS)
    m = re.search(r"Internet [Aa]ddress is (?P<ip>\d+\.\d+\.\d+\.\d+)/(?P<pfx>\d+)", text)
    if m:
        out["ip"] = m.group("ip")
        out["mask"] = _prefix_to_mask(int(m.group("pfx")))
        return out

    # Legacy IOS form: address + separate subnet mask
    m = re.search(r"Internet address is (?P<ip>\d+\.\d+\.\d+\.\d+),"
                  r" subnet mask (?P<mask>\d+\.\d+\.\d+\.\d+)", text, re.I)
    if m:
        out["ip"] = m.group("ip")
        out["mask"] = m.group("mask")
    return out


def _prefix_to_mask(prefix):
    bits = (0xffffffff >> (32 - prefix)) << (32 - prefix) if prefix else 0
    return ".".join(str((bits >> (24 - 8 * i)) & 0xff) for i in range(4))


# --------------------------------------------------------------------------- #
# show ip interface brief   (the exact form captured in the lab session)
#   Vlan500   192.168.0.1   YES manual up   up
# --------------------------------------------------------------------------- #
def parse_ip_int_brief(text, iface=None):
    """
    Return {iface_name: {"ip","ok","method","status","protocol"}}.
    If `iface` is given (e.g. 'Vlan500'), return just that one dict or {}.
    """
    text = text or ""
    rows = {}
    row_re = re.compile(
        r"^(?P<if>\S+)\s+(?P<ip>\d+\.\d+\.\d+\.\d+|unassigned)\s+"
        r"(?P<ok>YES|NO)\s+(?P<method>\S+)\s+"
        r"(?P<status>administratively down|up|down)\s+(?P<proto>up|down)\s*$"
    )
    for line in text.splitlines():
        m = row_re.match(line.strip())
        if not m:
            continue
        rows[m.group("if")] = {
            "ip": None if m.group("ip") == "unassigned" else m.group("ip"),
            "ok": m.group("ok") == "YES",
            "method": m.group("method"),
            "status": m.group("status"),
            "protocol": m.group("proto"),
        }
    if iface:
        return rows.get(iface, {})
    return rows


# --------------------------------------------------------------------------- #
# show interfaces trunk
# --------------------------------------------------------------------------- #
def parse_trunk_allowed(text, os_type="ios"):
    """
    Return {iface: {"allowed": set(int), "active": set(int)}}.

    IOS prints two relevant sections:
       "Port      Vlans allowed on trunk"
       "Port      Vlans allowed and active in management domain"
    NX-OS prints similar headers. We capture both so we can assert the VLAN is
    not only *allowed* (config intent) but *active* (actually forwarding / STP
    not pruning it) - a check the SOP's validation omits.
    """
    text = text or ""
    sections = {
        "allowed": r"Vlans allowed on trunk",
        "active": r"Vlans allowed and active in management domain",
    }
    result = {}
    for key, header in sections.items():
        for iface, vlans in _parse_trunk_section(text, header):
            iface = canonical_ifname(iface)
            result.setdefault(iface, {"allowed": set(), "active": set()})
            result[iface][key] |= vlans
    return result


def _parse_trunk_section(text, header_regex):
    """Yield (iface, set_of_vlan_ids) for the block following a header line."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if re.search(header_regex, lines[i]):
            i += 1
            while i < len(lines) and lines[i].strip():
                m = re.match(r"^\s*(?P<if>\S+)\s+(?P<vlans>[\d,\-]+)\s*$", lines[i])
                if m:
                    yield m.group("if"), _expand_vlan_ranges(m.group("vlans"))
                elif not re.match(r"^\s*\S+\s+", lines[i]):
                    break
                i += 1
        else:
            i += 1


def _expand_vlan_ranges(spec):
    out = set()
    for token in spec.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            lo, hi = token.split("-")
            out.update(range(int(lo), int(hi) + 1))
        else:
            out.add(int(token))
    return out


# --------------------------------------------------------------------------- #
# Build the pass/fail report consumed by the validate role's assert
# --------------------------------------------------------------------------- #
def vlan_validation_report(facts, expected):
    """
    facts    : {"vlan": parse_vlan_brief(...), "svi": parse_svi_state(...),
                "trunks": parse_trunk_allowed(...), "ping_ok": bool}
    expected : {"vlan_id", "vlan_name", "svi_ip", "svi_mask",
                "trunk_ports": [..], "action": create|modify|remove,
                "expect_present": bool}
    Returns  : {"passed": bool, "checks": [{"name","ok","detail"}...]}
    """
    checks = []
    action = expected.get("action", "create")
    present = expected.get("expect_present", action != "remove")
    vid = int(expected["vlan_id"])

    vlan = (facts.get("vlan") or {}).get(vid)
    if present:
        ok = bool(vlan) and vlan["status"].startswith("active")
        detail = vlan or "VLAN not found"
        checks.append(_chk("vlan_active", ok, detail))
        if vlan and expected.get("vlan_name"):
            nm_ok = vlan["name"] == expected["vlan_name"]
            checks.append(_chk("vlan_name", nm_ok,
                               f"got={vlan['name']} want={expected['vlan_name']}"))
    else:
        checks.append(_chk("vlan_absent", vlan is None,
                           "still present" if vlan else "removed"))

    svi = facts.get("svi") or {}
    if present and expected.get("svi_ip"):
        up = svi.get("line") == "up" and svi.get("protocol") == "up"
        ip_ok = svi.get("ip") == expected["svi_ip"]
        mask_ok = (not expected.get("svi_mask")) or svi.get("mask") == expected["svi_mask"]
        checks.append(_chk("svi_up", up, svi))
        checks.append(_chk("svi_ip", ip_ok,
                           f"got={svi.get('ip')} want={expected['svi_ip']}"))
        checks.append(_chk("svi_mask", mask_ok,
                           f"got={svi.get('mask')} want={expected.get('svi_mask')}"))
    elif not present:
        gone = not svi.get("ip")
        checks.append(_chk("svi_removed", gone, svi))

    trunks = facts.get("trunks") or {}
    for port in expected.get("trunk_ports", []):
        tp = trunks.get(port, {"allowed": set(), "active": set()})
        if present:
            allow_ok = vid in tp["allowed"]
            active_ok = vid in tp["active"]
            checks.append(_chk(f"trunk_allowed:{port}", allow_ok,
                               sorted(tp["allowed"])))
            # active is a warning-level check, not hard fail (STP may prune)
            checks.append(_chk(f"trunk_active:{port}", active_ok,
                               sorted(tp["active"]), warn=True))
        else:
            checks.append(_chk(f"trunk_removed:{port}", vid not in tp["allowed"],
                               sorted(tp["allowed"])))

    if present and "ping_ok" in facts:
        checks.append(_chk("dataplane_ping", bool(facts["ping_ok"]),
                           facts.get("ping_ok")))

    hard = [c for c in checks if not c["warn"]]
    passed = all(c["ok"] for c in hard)
    return {"passed": passed, "checks": checks}


def _chk(name, ok, detail, warn=False):
    return {"name": name, "ok": bool(ok), "detail": detail, "warn": warn}


class FilterModule(object):
    def filters(self):
        return {
            "parse_vlan_brief": parse_vlan_brief,
            "parse_svi_state": parse_svi_state,
            "parse_ip_int_brief": parse_ip_int_brief,
            "parse_trunk_allowed": parse_trunk_allowed,
            "vlan_validation_report": vlan_validation_report,
            "canonical_ifname": canonical_ifname,
        }
