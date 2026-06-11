# VLAN Create Automation (Catalyst IOS-XE)

Automates VLAN creation exactly as captured in the lab run (VLAN 500 /
Volvo_Testing on `PNP_Switch.nplab.local`), driven by the change-request fields
collected through an AWX survey. The VLAN ID is assumed already reserved in
NSOT/IPAM for the site (as the manual run was).

## What the requester provides (AWX survey)

1. **VLAN ID** 2. **Switch CI info** 3. **SVI IP range (CIDR)**
4. **Purpose / VLAN name** 5. **Interface(s) to assign**

Import `survey/vlan_survey.json` into the AWX Job Template survey.

## Run from CLI (dry run first)

```bash
ansible-galaxy collection install cisco.ios ansible.netcommon ansible.utils

ansible-playbook playbooks/vlan_create.yml -e @vars/example_from_survey.yml --check
ansible-playbook playbooks/vlan_create.yml -e @vars/example_from_survey.yml
```

## What it does (mirrors the capture)

1. **NSOT existence pre-check (non-blocking, first step)** — queries Nautobot for
   the VLAN ID at the site. If it is not reserved, it logs a warning and keeps
   going; it never pauses the run. Skipped if `nautobot_url` is blank.
2. Normalises inputs — sanitises the VLAN name (spaces → `_`, IOS rejects spaces),
   derives gateway (`.1`) and mask from the CIDR.
3. Pre-checks `show vlan brief` and aborts if the ID already exists with a
   different name.
4. Reads each interface's running-config and classifies trunk vs access, so
   `switchport trunk allowed vlan add` is only used on existing trunks (the safe,
   captured behaviour — never prunes other VLANs).
5. Pushes the L2 VLAN, SVI, and trunk membership.
6. Validates in the captured order — VLAN active → VLAN on trunk
   (allowed+active+forwarding) → SVI up/up — because the SVI protocol only comes
   up once the VLAN is active on a trunk.
7. Saves once after validation passes.

Every run writes a **timestamped log** (`logs/vlan_id<ID>_<timestamp>.log` and
`.json`) capturing each task's outcome and a final summary. See
`docs/survey_to_command_mapping.md`.

## Files

| Path | Purpose |
|------|---------|
| `survey/vlan_survey.json` | AWX survey capturing the request fields |
| `playbooks/vlan_create.yml` | the create automation (NSOT check → push → validate) |
| `templates/vlan_create_ios.j2` | config template (matches captured commands) |
| `filter_plugins/vlan_parsers.py` | parses show vlan brief / ip int br / trunk |
| `callback_plugins/run_logger.py` | timestamped per-run log (right + wrong) |
| `group_vars/all.yml` | NSOT URL/token/location (vault-backed) |
| `vars/example_from_survey.yml` | example survey payload |
| `docs/survey_to_command_mapping.md` | proof it matches the captured run |

## Scope (this phase)

Catalyst IOS-XE **create** only, with a non-blocking NSOT existence check and
per-run logging. Modify/remove, NSOT status flip, and Nexus are next once their
flows are captured the same way. The automation **consumes** a VLAN ID that was
already decided and reserved upstream — it does not allocate IDs itself.
