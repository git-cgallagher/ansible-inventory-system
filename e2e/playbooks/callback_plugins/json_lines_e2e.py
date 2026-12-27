"""Stdout callback for the end-to-end tests: one ``E2E {json}`` line per task result, then the
recap. (ansible-core has no JSON callback of its own.)"""

from __future__ import annotations

DOCUMENTATION = """
name: json_lines_e2e
type: stdout
short_description: One JSON line per task result
description: For the end-to-end tests in e2e/.
"""

import json

from ansible.plugins.callback import CallbackBase


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "stdout"
    CALLBACK_NAME = "json_lines_e2e"

    def _line(self, doc):
        self._display.display("E2E " + json.dumps(doc, default=str))

    def _result(self, result, status):
        # ``result.result`` since ansible-core 2.19, ``_result`` before
        task, host, data = (getattr(result, n, None) or getattr(result, "_" + n) for n in ("task", "host", "result"))
        self._line({"task": task.get_name(), "host": host.get_name(), "status": status, "result": data})

    def v2_runner_on_ok(self, result):
        self._result(result, "ok")

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self._result(result, "failed")

    def v2_runner_on_unreachable(self, result):
        self._result(result, "unreachable")

    def v2_playbook_on_stats(self, stats):
        self._line({"stats": {h: stats.summarize(h) for h in stats.processed}})
