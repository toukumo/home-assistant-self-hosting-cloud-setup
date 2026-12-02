"""Minimal Supervisor API client for the app (token from SUPERVISOR_TOKEN)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

# The override exists for the end-to-end test with a stand-in Supervisor.
BASE = os.environ.get("SELFHOST_SUPERVISOR_URL", "http://supervisor")


class SupervisorError(RuntimeError):
    """A Supervisor or Core API call failed."""


class Supervisor:
    def __init__(self, base: str = BASE, token: str | None = None) -> None:
        self.base = base
        self.token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN", "")

    def _call(self, path: str, method: str = "GET", body: dict | None = None, timeout: int = 120):
        if not self.token:
            raise SupervisorError("Supervisor token unavailable")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(1024 * 1024)
        except (OSError, urllib.error.URLError) as err:
            raise SupervisorError(f"{method} {path} failed") from err
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise SupervisorError(f"{method} {path} returned invalid data") from None

    def api(self, path: str, method: str = "GET", body: dict | None = None):
        """Supervisor endpoints wrap results as {"result": "ok", "data": ...}."""
        result = self._call(path, method, body)
        if not isinstance(result, dict) or result.get("result") != "ok":
            raise SupervisorError(f"{method} {path} rejected")
        return result.get("data") or {}

    def core_version(self) -> str:
        return str(self.api("/core/info").get("version", ""))

    def core_running(self) -> bool:
        try:
            return self._call("/core/api/config", timeout=20).get("state") == "RUNNING"
        except SupervisorError:
            return False

    def busy(self) -> bool:
        """True while Supervisor runs a job such as a backup or an update."""
        jobs = self.api("/jobs/info").get("jobs", [])
        return any(isinstance(job, dict) and not job.get("done") for job in jobs)

    def check_config(self) -> None:
        self.api("/core/check", "POST")

    def restart_core(self) -> None:
        self.api("/core/restart", "POST")

    def notify(self, title: str, message: str, notification_id: str) -> None:
        self._call("/core/api/services/persistent_notification/create", "POST",
                   {"title": title, "message": message, "notification_id": notification_id}, timeout=20)

    def dismiss(self, notification_id: str) -> None:
        self._call("/core/api/services/persistent_notification/dismiss", "POST",
                   {"notification_id": notification_id}, timeout=20)

    def keep_running(self) -> None:
        """Start with HAOS, restart on crash and update automatically."""
        self.api("/addons/self/options", "POST", {"boot": "auto", "watchdog": True, "auto_update": True})
