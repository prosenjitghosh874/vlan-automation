# Survey field → command → captured output (VLAN create)

This maps each survey input and each automation step to the **actual commands and
outputs captured** in the lab run (VLAN 500 / Volvo_Testing on
`PNP_Switch.nplab.local`, IOS-XE), done after the VLAN was reserved in NSOT/IPAM.

## Request inputs (AWX survey → playbook vars)

| Survey field | Var | Example (captured run) | Used in |
|---|---|---|---|
| VLAN ID | `vlan_id` | 500 | `vlan 500`, SVI, trunk add |
| Switch CI info | `switch_ci` | PNP_Switch.nplab.local | target host |
| SVI IP range (CIDR) | `svi_ip_range` | 192.168.0.0/16 | gateway 192.168.0.1, mask 255.255.0.0 |
| Purpose / VLAN name | `vlan_name` | "Volvo Testing" → `Volvo_Testing` | `name`, SVI `description` |
| Interface(s) | `vlan_interfaces` | GigabitEthernet1/0/3 | trunk `allowed vlan add` |

Two normalisations learned from the capture:
- **Name:** `name Volvo Test` returned `% Invalid input`. Spaces/specials → `_`, max 32 chars. So "Volvo Testing" is pushed as `Volvo_Testing`.
- **Gateway/mask:** derived from the CIDR — first usable host (`.1`) and the prefix netmask. `192.168.0.0/16` → `192.168.0.1 255.255.0.0`.

## Config pushed (matches the captured session)

```
vlan 500
 name Volvo_Testing
interface Vlan500
 description Volvo_Testing
 ip address 192.168.0.1 255.255.0.0
 no shutdown
interface GigabitEthernet1/0/3
 switchport trunk allowed vlan add 500
```

## Validation: step → command → success token (from real output)

| Step | Command | Success token (captured) | Failure looks like |
|---|---|---|---|
| L2 VLAN created | `show vlan brief` | row `500  Volvo_Testing  active` | row absent, or name mismatch |
| VLAN on trunk | `show interfaces trunk` | `500` in **allowed** AND **active** AND **forwarding** lists for Gi1/0/3 (`222,500`) | `500` missing from a list |
| SVI up | `show ip interface brief` | `Vlan500  192.168.0.1  YES manual up  up` | protocol `down` |
| SVI config | `show running-config interface Vlan500` | `ip address 192.168.0.1 255.255.0.0` present | line absent |

**Ordering matters (captured behaviour):** right after SVI creation, `show ip int br`
showed `Vlan500 ... up  down` — line protocol **down**. It only became `up/up`
**after** `switchport trunk allowed vlan add 500` put the VLAN on an active trunk.
So the playbook adds the VLAN to the trunk **before** asserting the SVI is up/up.

## Why `allowed vlan add` was safe here

`show run interface gi1/0/3` before the change showed it was already a trunk with
an explicit list (`switchport trunk allowed vlan 222`, `switchport mode trunk`).
With a list already present, `add 500` appends (`222,500`) rather than pruning.
The playbook reads each interface's running-config first and only uses `add` on
ports already in `switchport mode trunk`; anything else is treated as access.

## Multiple interfaces (canonicalisation + per-interface isolation)

The interface field accepts several interfaces (comma, newline, or space
separated), mixing trunk and access ports.

- **Name canonicalisation:** every interface — and every key parsed from
  `show interfaces trunk` — is normalised to one short form
  (`GigabitEthernet1/0/3`, `gi 1/0/3`, `Gi1/0/3` → `Gi1/0/3`; `TenGigabitEthernet1/1`
  → `Te1/1`; `Ethernet1/5` → `Eth1/5`; `Port-channel10` → `Po10`). This stops the
  long-vs-short mismatch that would otherwise cause a *false* trunk-validation
  failure.
- **Per-interface isolation:** the L2 VLAN + SVI are pushed once (core change,
  must succeed). Each interface's membership is then pushed in its own isolated
  task — a bad/missing port is recorded and the others continue; the run is not
  aborted.
- **Tally in the run log:** a summary line records how many interfaces
  configured and validated, with a per-interface verdict, e.g.

  ```
  Interfaces: 3/4 configured, 3/4 validated |
  Gi1/0/3(trunk)=OK, Gi1/0/4(trunk)=CFG-FAIL, Gi1/0/10(access)=OK, Te1/1(trunk)=OK
  ```

  Trunk ports are validated as *allowed + active* on the trunk; access ports are
  validated as configured. Set `fail_on_partial: true` to make the run fail when
  any interface did not configure + validate (default is report-and-continue).

## Not yet captured (so not automated in this phase)

- **Modify** and **Remove** flows — no captured session yet; same approach once captured.
- **Nexus (NX-OS)** — capture was Catalyst IOS-XE only.

## NSOT existence pre-check (non-blocking, first step)

Before touching the switch, the playbook asks NSOT: *is this VLAN ID actually
reserved for the site?* It calls the Nautobot REST API:

```
GET {nautobot_url}/api/ipam/vlans/?vid={vlan_id}&location={nsot_location}
```

- If reserved → logs `NSOT OK` with the NSOT name and status.
- If **not** reserved → logs `NSOT WARNING ... proceeding anyway`. The run is
  **never paused** by this check (`failed_when: false`); it is purely advisory
  and recorded for follow-up.
- If `nautobot_url` is blank (e.g. a lab run) → the check is skipped and logged.

The VLAN ID always arrives pre-decided and pre-reserved by the network/business
team (existing VLAN, next-in-series, or a Golden-template ID); the automation
only *consumes* it. This check just catches a fat-fingered ID in the ticket.

## Per-run timestamped log

A callback plugin (`callback_plugins/run_logger.py`) writes one log per run to
`$VLAN_LOG_DIR` (default `logs/`):

```
logs/vlan_id500_20260611_085200.log     # human-readable, line per task
logs/vlan_id500_20260611_085200.json    # structured events + summary
```

Each task is recorded as OK / CHANGED / SKIPPED / FAILED / IGNORED / UNREACHABLE
with its message, and the file ends with an outcome summary, e.g.:

```
Outcome: SUCCESS  |  ok=12 changed=3 failed=0 ignored=1 skipped=2 unreachable=0  |  6.4s
```

An *ignored* result (like the NSOT warning) does not flip the outcome to FAILED.

