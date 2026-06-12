# VLAN Create Automation (Catalyst IOS-XE)

Automates VLAN creation exactly as captured in the lab run (VLAN 500 /
Volvo_Testing), driven by the change-request fields collected through an AWX
survey. The VLAN ID is assumed already reserved in NSOT/IPAM for the site.

## Inventory model

Inventory is **localhost only**. The switch is **not** in inventory — its
**IP is passed at runtime in `switch_ci`** and registered dynamically with
`add_host` (group `vlan_target`). Device login is supplied by the **AWX Machine
credential** (injected as `ansible_user` / `ansible_password` /
`ansible_become_password`), not stored in the repo.

## What the requester provides (AWX survey)

1. **VLAN ID** 2. **Switch CI info** (switch management IP)
3. **SVI IP range (CIDR)** 4. **Purpose / VLAN name** 5. **Interface(s)**

Import `survey/vlan_survey.json` into the Job Template survey. (`nsot_location`
is intentionally not a survey field; set it in `group_vars/all.yml` or pass
`-e nsot_location=...` when per-site NSOT scoping is wanted.)

## AWX Job Template setup (VLAN_Create)

1. **Inventory:** an inventory whose only host is `localhost`.
2. **Project:** VLAN_Automation (synced to the repo).
3. **Playbook:** `playbooks/vlan_create.yml`.
4. **Credentials:** attach a **Machine** credential for the switch SSH/enable
   login. If the enable password differs from the login password, set it in the
   credential's *Privilege Escalation Password* field. (Add a **Vault**
   credential too only if you use NSOT and keep its token in `group_vars/vault.yml`.)
5. **Survey:** import `survey/vlan_survey.json`; mark `vlan_id`, `switch_ci`,
   `vlan_name` required.
6. **First run:** tick **Check** (prompt on launch → Check) to preview the
   rendered config without pushing, then run for real.

## Run from CLI (test without AWX)

```bash
ansible-galaxy collection install cisco.ios ansible.netcommon ansible.utils

ansible-playbook playbooks/vlan_create.yml -e @vars/example_from_survey.yml \
  -e ansible_user=admin -e ansible_password=secret --check     # preview
ansible-playbook playbooks/vlan_create.yml -e @vars/example_from_survey.yml \
  -e ansible_user=admin -e ansible_password=secret             # apply
```

## What it does (mirrors the capture)

1. **Play 1 (localhost):** non-blocking NSOT existence check (skipped if
   `nautobot_url` is blank), then `add_host` registers the switch IP as a target.
2. **Play 2 (the switch):** normalises inputs — sanitises the VLAN name
   (spaces → `_`, IOS rejects spaces), derives gateway (`.1`) and mask from the
   CIDR; pre-checks `show vlan brief`; classifies each interface trunk vs access
   so `allowed vlan add` is only used on existing trunks; pushes L2 VLAN + SVI +
   trunk membership; validates in captured order (VLAN active → on trunk
   allowed+active → SVI up/up); saves once.

Every run writes a **timestamped log** (`logs/vlan_id<ID>_<timestamp>.log` and
`.json`) capturing each task's outcome and a final summary. In AWX the full run
output is also kept in the job record. See `docs/survey_to_command_mapping.md`.

## Files

| Path | Purpose |
|------|---------|
| `survey/vlan_survey.json` | AWX survey (5 request fields) |
| `playbooks/vlan_create.yml` | localhost prep + dynamic-target device play |
| `templates/vlan_create_ios.j2` | config template (matches captured commands) |
| `filter_plugins/vlan_parsers.py` | parses show vlan brief / ip int br / trunk |
| `callback_plugins/run_logger.py` | timestamped per-run log (right + wrong) |
| `group_vars/all.yml` | NSOT URL/token/location (vault-backed) |
| `inventory/hosts.yml` | localhost only |
| `vars/example_from_survey.yml` | example survey payload |
| `docs/survey_to_command_mapping.md` | proof it matches the captured run |

## Scope (this phase)

Catalyst IOS-XE **create** only, with a non-blocking NSOT check and per-run
logging. The automation **consumes** a VLAN ID decided/reserved upstream — it
does not allocate IDs. Modify/remove, NSOT status flip, and Nexus are next.
