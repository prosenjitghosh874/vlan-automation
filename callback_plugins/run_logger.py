# callback_plugins/run_logger.py
#
# Writes ONE timestamped log file per playbook run that captures everything that
# went right and wrong: every task's status (ok / changed / failed / skipped /
# unreachable), the assertion / debug messages, and a final summary with an
# overall outcome. Runs alongside the normal stdout output (notification type),
# so it does not change what you see on screen.
#
# Enable in ansible.cfg:
#   [defaults]
#   callback_plugins = callback_plugins
#   callbacks_enabled = run_logger
#
# Log directory: $VLAN_LOG_DIR (default: ./logs)

from __future__ import annotations
import os
import json
import time
import datetime

from ansible.plugins.callback import CallbackBase


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "notification"
    CALLBACK_NAME = "run_logger"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        self.log_dir = os.environ.get("VLAN_LOG_DIR", "logs")
        try:
            os.makedirs(self.log_dir, exist_ok=True)
        except Exception:
            self.log_dir = "."
        self.start = time.time()
        self.ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.events = []
        self.counts = {"ok": 0, "changed": 0, "failed": 0, "ignored": 0,
                       "skipped": 0, "unreachable": 0}
        self.fh = None
        self.txt_path = None
        self.json_path = None
        self.meta = {}

    # ---- file setup (named with the VLAN id once we can read it) -----------
    def _open(self, tag="run"):
        if self.fh:
            return
        base = "vlan_{tag}_{ts}".format(tag=tag, ts=self.ts)
        self.txt_path = os.path.join(self.log_dir, base + ".log")
        self.json_path = os.path.join(self.log_dir, base + ".json")
        try:
            self.fh = open(self.txt_path, "a", encoding="utf-8")
        except Exception:
            self.fh = open(os.path.join(".", base + ".log"), "a", encoding="utf-8")
            self.txt_path = self.fh.name
        self._line("=" * 68)
        self._line("VLAN automation run started {0}".format(
            datetime.datetime.now().isoformat(timespec="seconds")))
        if self.meta:
            self._line("Inputs: " + json.dumps(self.meta))
        self._line("=" * 68)

    def _line(self, text):
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.fh.write("[{0}] {1}\n".format(stamp, text))
        self.fh.flush()

    def v2_playbook_on_play_start(self, play):
        # try to pull the key request inputs so the file name + header are useful
        try:
            vm = play.get_variable_manager()
            allv = vm.get_vars(play=play)
            for k in ("vlan_id", "switch_ci", "vlan_name", "svi_ip_range",
                      "vlan_interfaces", "nsot_location", "vlan_action"):
                if k in allv and allv[k] not in (None, ""):
                    self.meta[k] = allv[k]
        except Exception:
            pass
        tag = "id{0}".format(self.meta["vlan_id"]) if self.meta.get("vlan_id") else "run"
        self._open(tag)

    # ---- task outcomes -----------------------------------------------------
    def _detail(self, result):
        r = result._result or {}
        bits = []
        if r.get("msg"):
            msg = r["msg"]
            if isinstance(msg, (list, tuple)):
                msg = " ".join(str(m) for m in msg)
            bits.append(str(msg))
        # assertion text
        if r.get("assertion"):
            bits.append("assert: {0}".format(r["assertion"]))
        return (" | " + " ; ".join(bits)) if bits else ""

    def _record(self, status, result, extra=""):
        if not self.fh:
            self._open()
        self.counts[status] = self.counts.get(status, 0) + 1
        task = result._task.get_name()
        host = result._host.get_name() if result._host else "localhost"
        detail = self._detail(result) + extra
        self._line("{0:<10} | {1} | {2}{3}".format(status.upper(), host, task, detail))
        self.events.append({
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "status": status, "host": host, "task": task,
            "detail": detail.lstrip(" |").strip(),
        })

    def v2_runner_on_ok(self, result):
        changed = bool((result._result or {}).get("changed"))
        self._record("changed" if changed else "ok", result)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        r = result._result or {}
        extra = ""
        if r.get("stdout_lines"):
            extra += " | stdout: " + " / ".join(r["stdout_lines"][:6])
        # an ignored failure must not mark the whole run FAILED
        self._record("ignored" if ignore_errors else "failed", result, extra)

    def v2_runner_on_skipped(self, result):
        self._record("skipped", result)

    def v2_runner_on_unreachable(self, result):
        self._record("unreachable", result)

    # ---- final summary -----------------------------------------------------
    def v2_playbook_on_stats(self, stats):
        if not self.fh:
            self._open()
        dur = round(time.time() - self.start, 1)
        failed = self.counts.get("failed", 0) + self.counts.get("unreachable", 0)
        outcome = "SUCCESS" if failed == 0 else "FAILED"
        self._line("-" * 68)
        self._line("Outcome: {0}  |  ok={ok} changed={changed} failed={failed} "
                   "ignored={ignored} skipped={skipped} unreachable={unreachable}"
                   "  |  {d}s".format(outcome, d=dur, **self.counts))
        self._line("-" * 68)
        try:
            with open(self.json_path, "w", encoding="utf-8") as jf:
                json.dump({
                    "started": self.ts,
                    "duration_s": dur,
                    "outcome": outcome,
                    "inputs": self.meta,
                    "counts": self.counts,
                    "events": self.events,
                }, jf, indent=2)
        except Exception:
            pass
        try:
            self.fh.close()
        except Exception:
            pass
