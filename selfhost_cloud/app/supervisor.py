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

    def _call(self, path: str, method: str = "GET", body: dict | None = None, timeout: int = 120,
              limit: int = 1024 * 1024, missing_ok: bool = False):
        if not self.token:
            raise SupervisorError("Supervisor token unavailable")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(limit + 1)
        except urllib.error.HTTPError as err:
            err.close()
            if missing_ok and err.code == 404:
                return None
            raise SupervisorError(f"{method} {path} failed ({err.code})") from None
        except (OSError, urllib.error.URLError) as err:
            raise SupervisorError(f"{method} {path} failed") from err
        if len(raw) > limit:
            raise SupervisorError(f"{method} {path} returned too much data")
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise SupervisorError(f"{method} {path} returned invalid data") from None

    def api(self, path: str, method: str = "GET", body: dict | None = None, timeout: int = 120):
        """Supervisor endpoints wrap results as {"result": "ok", "data": ...}."""
        result = self._call(path, method, body, timeout)
        if not isinstance(result, dict) or result.get("result") != "ok":
            raise SupervisorError(f"{method} {path} rejected")
        return result.get("data") or {}

    def core_info(self) -> dict:
        """version, version_latest and update_available of Home Assistant Core."""
        return self.api("/core/info")

    def core_version(self) -> str:
        return str(self.core_info().get("version", ""))

    def core_config(self) -> dict | None:
        """Core's /api/config (state, recovery_mode, safe_mode), or None."""
        try:
            result = self._call("/core/api/config", timeout=20)
        except SupervisorError:
            return None
        return result if isinstance(result, dict) else None

    def core_running(self) -> bool:
        return (self.core_config() or {}).get("state") == "RUNNING"

    def core_log(self, limit: int = 1024 * 1024) -> str:
        """The start of Core's log since its latest boot, as plain text (never sent anywhere)."""
        if not self.token:
            raise SupervisorError("Supervisor token unavailable")
        request = urllib.request.Request(self.base + "/core/logs/latest", headers={
            "Authorization": "Bearer " + self.token, "Accept": "text/plain"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read(limit).decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            err.close()
            raise SupervisorError(f"GET /core/logs/latest failed ({err.code})") from None
        except OSError as err:
            raise SupervisorError("GET /core/logs/latest failed") from err

    def app_info(self) -> dict:
        """This app's own info (version, version_latest, update_available)."""
        return self.api("/addons/self/info")

    def core_update(self, version: str) -> None:
        """Install exactly this Core version; Supervisor makes a backup first.

        This can take many minutes (backup, download, start); callers run it
        in the background and confirm the result through core_info().
        """
        self.api_long("/core/update", {"version": version, "backup": True})

    def api_long(self, path: str, body: dict) -> None:
        result = self._call(path, "POST", body, timeout=3600)
        if not isinstance(result, dict) or result.get("result") != "ok":
            raise SupervisorError(f"POST {path} rejected")

    def core_state(self, entity_id: str) -> dict | None:
        """One entity state from Core, or None when it does not exist."""
        result = self._call(f"/core/api/states/{entity_id}", timeout=20, missing_ok=True)
        return result if isinstance(result, dict) else None

    def core_states(self) -> list:
        result = self._call("/core/api/states", timeout=30, limit=16 * 1024 * 1024)
        return result if isinstance(result, list) else []

    def call_service(self, domain: str, service: str, data: dict) -> None:
        self._call(f"/core/api/services/{domain}/{service}", "POST", data, timeout=30)

    def busy(self) -> bool:
        """True while Supervisor runs a job such as a backup or an update."""
        jobs = self.api("/jobs/info").get("jobs", [])
        return any(isinstance(job, dict) and not job.get("done") for job in jobs)

    def check_config(self) -> None:
        # Supervisor runs Core's config check in a new container; slow on a small board.
        self.api("/core/check", "POST", timeout=600)

    def restart_core(self) -> None:
        self.api("/core/restart", "POST")

    def stop_core(self) -> None:
        """Stop Core and wait until it has stopped (it saves its files first)."""
        result = self._call("/core/stop", "POST", {}, timeout=600)
        if not isinstance(result, dict) or result.get("result") != "ok":
            raise SupervisorError("POST /core/stop rejected")

    def start_core(self) -> None:
        result = self._call("/core/start", "POST", {}, timeout=900)
        if not isinstance(result, dict) or result.get("result") != "ok":
            raise SupervisorError("POST /core/start rejected")

    def notify(self, title: str, message: str, notification_id: str) -> None:
        self._call("/core/api/services/persistent_notification/create", "POST",
                   {"title": title, "message": message, "notification_id": notification_id}, timeout=20)

    def dismiss(self, notification_id: str) -> None:
        self._call("/core/api/services/persistent_notification/dismiss", "POST",
                   {"notification_id": notification_id}, timeout=20)

    def keep_running(self) -> None:
        """Start with HAOS, restart on crash and update automatically."""
        self.api("/addons/self/options", "POST", {"boot": "auto", "watchdog": True, "auto_update": True})
