"""Hold back a Core update that would stop Self-hosted Cloud, before it is installed.

When Home Assistant offers a new Core, the app reads that release's Cloud
integration from GitHub and its hass-nabucasa from PyPI (public files, no
token or HA data sent; nothing fetched is imported or run) and applies the
shim's start rules to the text. If Cloud would stop, the app presses "Skip"
on that update (the same button the owner has; reversible in Settings >
Updates) and says why. Once an app update supports that version, the app
un-skips it again, but never a skip the owner set.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.request
import zipfile

import sdk_check

LOG = logging.getLogger("selfhost.gate")
BLOCKED = frozenset({"2026.11.2"})
NOTIFICATION_ID = "selfhost_cloud_update_hold"
CORE_RAW = "https://raw.githubusercontent.com/home-assistant/core/{version}/homeassistant/components/cloud/{name}"
PYPI = "https://pypi.org/pypi/hass-nabucasa/{version}/json"
SNITUN_PYPI = "https://pypi.org/pypi/snitun/{version}/json"
VERSION = re.compile(r"\d{4}\.\d{1,2}\.\d{1,3}(?:b\d{1,3})?")
MAX_WHEEL = 5 * 1024 ** 2
MAX_FILE = 1024 ** 2
USER_AGENT = "selfhost-cloud-app"
RETRY_SECONDS = 1800

HELD = (
    "Home Assistant {version} is held back: with it, Self-hosted Cloud would stop (remote access, voice and "
    "backups). Nothing else changes and Home Assistant keeps running on {installed}, which you can keep "
    "using. If a newer Self-hosted Cloud app supports this version later, the update is offered again by "
    "itself. It also holds back the other fixes in that "
    "release; to install it anyway, open Settings > Updates, show skipped updates and install it.",
    "Home Assistant {version} 업데이트를 보류했습니다. 이 버전에서는 Self-hosted Cloud(원격 접속·음성·백업)가 "
    "멈춥니다. 다른 것은 바뀌지 않고 Home Assistant는 {installed}로 계속 동작하며 그대로 써도 됩니다. "
    "나중에 새 Self-hosted Cloud 앱이 이 버전을 지원하면 업데이트가 저절로 다시 표시됩니다. 그 릴리스의 다른 수정도 함께 보류됩니다. 그래도 설치하려면 "
    "설정 > 업데이트에서 건너뛴 업데이트를 표시해 설치하세요.",
    "Home Assistant {version} の更新を保留しました。このバージョンでは Self-hosted Cloud(リモートアクセス・音声・"
    "バックアップ)が止まります。ほかは何も変わらず、Home Assistant は {installed} のまま動作し、"
    "そのまま使えます。後で新しい Self-hosted Cloud アプリがこのバージョンに対応すると、更新は自動で再表示されます。そのリリースの他の修正も保留されます。"
    "それでもインストールする場合は、設定 > 更新 でスキップした更新を表示してインストールしてください。",
)
NOT_HELD = (
    "Home Assistant {version} would stop Self-hosted Cloud (remote access, voice and backups), and the app "
    "could not hold the update back (automatic updates are on, or the update was not found). Do not install "
    "it; the current version keeps working. Turn off automatic updates for Home Assistant Core so the app can "
    "hold it back. If a newer Self-hosted Cloud app supports it later, this message goes away by itself.",
    "Home Assistant {version}에서는 Self-hosted Cloud(원격 접속·음성·백업)가 멈추는데, 앱이 업데이트를 보류하지 "
    "못했습니다(자동 업데이트가 켜져 있거나 업데이트 항목을 찾지 못함). 설치하지 마세요. "
    "지금 버전으로 계속 동작합니다. 앱이 보류할 수 있도록 Home Assistant Core 자동 업데이트를 꺼 두세요. 나중에 새 "
    "Self-hosted Cloud 앱이 지원하면 이 알림은 저절로 사라집니다.",
    "Home Assistant {version} では Self-hosted Cloud(リモートアクセス・音声・バックアップ)が止まりますが、"
    "アプリは更新を保留できませんでした(自動更新がオン、または更新が見つからない)。インストールしないで"
    "ください。今のバージョンで動作し続けます。アプリが保留できるよう Home Assistant Core の自動更新をオフにして"
    "ください。後で新しい Self-hosted Cloud アプリが対応すると、この通知は自動で消えます。",
)
BLOCKED_INSTALLED = (
    "Home Assistant {version} must not be used with Self-hosted Cloud. Install a newer version from "
    "Settings > Updates.",
    "Home Assistant {version}은 Self-hosted Cloud와 함께 쓰면 안 되는 버전입니다. 설정 > 업데이트에서 더 새 "
    "버전을 설치하세요.",
    "Home Assistant {version} は Self-hosted Cloud と一緒に使えないバージョンです。設定 > 更新 から新しい"
    "バージョンをインストールしてください。",
)


class Inconclusive(Exception):
    """A public file could not be read; try again next time."""


def fetch(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read(limit + 1)
    except OSError as err:
        raise Inconclusive(type(err).__name__) from None
    if len(body) > limit:
        raise Inconclusive("too_large")
    return body


def _json(body: bytes):
    try:
        return json.loads(body)
    except ValueError:
        raise Inconclusive("invalid_json") from None


def sdk_files(version: str, get=fetch) -> dict[str, str]:
    """hass_nabucasa/*.py of a release, read from the PyPI wheel in memory."""
    return wheel_files(_json(get(PYPI.format(version=version), MAX_FILE * 4)), "hass_nabucasa", get)


def snitun_default(sdk_version: str, get=fetch) -> int | None:
    """The tunnel protocol the snitun pinned by this hass-nabucasa uses by default, or None."""
    meta = _json(get(PYPI.format(version=sdk_version), MAX_FILE * 4))
    pin = None
    for requirement in ((meta.get("info") or {}).get("requires_dist") or []) if isinstance(meta, dict) else []:
        match = re.fullmatch(r"snitun\s*\(?\s*==\s*([0-9][0-9A-Za-z.+-]{0,40})\s*\)?\s*(;.*)?", str(requirement).strip())
        if match:
            pin = match.group(1)
    if pin is None:
        return None
    files = wheel_files(_json(get(SNITUN_PYPI.format(version=pin), MAX_FILE * 4)), "snitun", get)
    for name, text in sorted(files.items()):
        if name.startswith("utils"):
            match = re.search(r"^DEFAULT_PROTOCOL_VERSION\s*(?::[^=\n]*)?=\s*(\d{1,3})\s*$", text, re.M)
            if match:
                return int(match.group(1))
    return None


def wheel_files(meta, package: str, get=fetch) -> dict[str, str]:
    """<package>/*.py from the py3-none-any wheel a PyPI JSON names, checked against its sha256."""
    for item in meta.get("urls", []) if isinstance(meta, dict) else []:
        name, digest = str(item.get("filename", "")), (item.get("digests") or {}).get("sha256", "")
        if name.endswith("-py3-none-any.whl") and re.fullmatch(r"[0-9a-f]{64}", str(digest)) \
                and str(item.get("url", "")).startswith("https://files.pythonhosted.org/"):
            body = get(item["url"], MAX_WHEEL)
            if hashlib.sha256(body).hexdigest() != digest:
                raise Inconclusive("sha256")
            files = {}
            try:
                with zipfile.ZipFile(io.BytesIO(body)) as archive:
                    for info in archive.infolist():
                        if re.fullmatch(rf"{package}/[A-Za-z0-9_/]+\.py", info.filename) \
                                and ".." not in info.filename:
                            if info.file_size > MAX_WHEEL:
                                raise Inconclusive("file_too_large")
                            files[info.filename[len(package) + 1:]] = archive.read(info).decode("utf-8", "replace")
            except zipfile.BadZipFile:
                raise Inconclusive("bad_wheel") from None
            return files
    raise Inconclusive("no_wheel")


def evaluate(version: str, get=fetch, sdk_cache: dict | None = None, server_max: int | None = None) -> list[str]:
    """Every reason the shim would report on that Core; [] means Cloud keeps working.

    server_max: the newest tunnel protocol the owner's server speaks (from its
    service list), used only when the SDK ignores the protocol the server sends.
    """
    if version in BLOCKED:
        return ["blocked_version"]
    manifest = _json(get(CORE_RAW.format(version=version, name="manifest.json"), MAX_FILE))
    init = get(CORE_RAW.format(version=version, name="__init__.py"), MAX_FILE).decode("utf-8", "replace")
    reasons, pin = sdk_check.check_core(init, manifest)
    if pin:
        cache = sdk_cache if sdk_cache is not None else {}
        if pin not in cache:
            cache[pin] = sdk_check.check_sdk(sdk_files(pin, get))
        reasons += cache[pin]
        if "snitun_protocol_not_read" in cache[pin] and type(server_max) is int:
            key = f"snitun@{pin}"
            if key not in cache:
                try:
                    cache[key] = snitun_default(pin, get)
                except Inconclusive:
                    # Keep the other findings; this one is looked at again next time.
                    reasons.append("snitun_unchecked")
                    return reasons
            if cache[key] is None:
                # The tunnel package was read but its protocol could not be
                # found: treat as a risk (held until an app update knows it).
                reasons.append("remote_access_at_risk")
                return reasons
            if type(cache[key]) is int and cache[key] > server_max:
                # The tunnel would ask for a protocol the server does not speak.
                reasons.append("remote_access_at_risk")
    return reasons


class Gate:
    def __init__(self, supervisor, data: Path, app_version: str, get=fetch, failed=None, server=None) -> None:
        self.supervisor, self.data, self.app_version, self.get = supervisor, Path(data), app_version, get
        # Versions this home went back from, with the app version that failed
        # on them (the manager's rollback record): held until a newer app.
        self.failed = failed or dict
        # What the owner's server reported about its tunnel ({"max_protocol": n}).
        self.server = server or dict

    def _load(self) -> dict:
        try:
            state = json.loads((self.data / "gate.json").read_text())
            if isinstance(state, dict):
                return state
        except (OSError, ValueError):
            pass
        return {}

    def _save(self, state: dict) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.data, prefix=".gate-")
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(state, stream, indent=2)
            os.replace(temporary, self.data / "gate.json")
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _entity(self, installed: str, latest: str) -> dict | None:
        """The Core update entity, found by its versions rather than its name."""
        def matches(item) -> bool:
            attributes = item.get("attributes") if isinstance(item, dict) else None
            return isinstance(attributes, dict) and attributes.get("installed_version") == installed \
                and attributes.get("latest_version") == latest
        usual = self.supervisor.core_state("update.home_assistant_core_update")
        if matches(usual):
            return usual
        states = self.supervisor.core_states()
        found = [item for item in states if isinstance(item, dict)
                 and str(item.get("entity_id", "")).startswith("update.")
                 and (item.get("attributes") or {}).get("installed_version") == installed
                 and (item.get("attributes") or {}).get("latest_version") == latest]
        found.sort(key=lambda item: item.get("entity_id") != "update.home_assistant_core_update")
        return found[0] if found else None

    def _failed_here(self, version: str) -> bool:
        try:
            return self.failed().get(version) == self.app_version
        except Exception:  # noqa: BLE001 - the static verdict still applies
            return False

    def _notify(self, state: dict, key: str, text: tuple, **values) -> None:
        if state.get("notified") == key:
            return
        try:
            self.supervisor.notify("Self-hosted Cloud", "\n\n".join(part.format(**values) for part in text),
                                   NOTIFICATION_ID)
            state["notified"] = key
        except Exception:  # noqa: BLE001 - best effort
            pass

    def run(self) -> dict:
        info = self.supervisor.core_info()
        installed, latest = str(info.get("version", "")), str(info.get("version_latest", ""))
        state = self._load()
        verdicts = state.setdefault("verdicts", {})
        held = state.setdefault("held", {})
        result = {"installed": installed, "latest": latest}
        # The server's tunnel facts appear in the shim status only some of the
        # time (not right after a start); learn them on every pass, keep the last.
        try:
            seen = (self.server() or {}).get("max_protocol")
        except Exception:  # noqa: BLE001 - unknown server: no tunnel check
            seen = None
        if type(seen) is int:
            state["server_max"] = seen
        try:
            if installed in BLOCKED:
                self._notify(state, f"installed:{installed}", BLOCKED_INSTALLED, version=installed)
                result["state"] = "blocked_installed"
                return result
            if not VERSION.fullmatch(latest) or latest == installed or not info.get("update_available"):
                self._release(state, held, keep=None)
                self._dismiss(state)
                result["state"] = "no_update"
                return result
            server_max = state.get("server_max") if type(state.get("server_max")) is int else None
            key = f"{latest}@{self.app_version}"
            if server_max is not None:
                key += f"#{server_max}"
            if key not in verdicts:
                retry = state.setdefault("retry_after", {})
                if retry.get(latest, 0) > time.time():
                    result["state"] = "unchecked"
                    return result
                try:
                    # SDK results depend on this app's rules, so they are kept per app version.
                    cache = state.setdefault("sdk", {}).setdefault(self.app_version, {})
                    found = evaluate(latest, self.get, cache, server_max)
                    result["reasons"] = found
                    if "snitun_unchecked" in found:
                        retry[latest] = time.time() + RETRY_SECONDS
                        others = [r for r in sdk_check.blocking(found) if r != "snitun_unchecked"]
                        if not others and not self._failed_here(latest):
                            # Only the tunnel check is missing: undecided. Keep any
                            # hold as it is and look again later.
                            result["state"] = "unchecked"
                            return result
                        if others:
                            # Held for another reason anyway; no need to look again.
                            verdicts[key] = [r for r in found if r != "snitun_unchecked"]
                    else:
                        verdicts[key] = found
                        retry.pop(latest, None)
                except Inconclusive as err:
                    LOG.info("Could not check Home Assistant %s yet (%s)", latest, err)
                    retry[latest] = time.time() + RETRY_SECONDS
                    result["state"] = "unchecked"
                    return result
            reasons = list(verdicts[key]) if key in verdicts else list(result["reasons"])
            if self._failed_here(latest):
                reasons.append("failed_on_this_home")
            stops = sdk_check.blocking(reasons)
            result["reasons"] = reasons
            if not stops:
                self._release(state, held, keep=None)
                self._dismiss(state)
                result["state"] = "compatible"
                return result
            self._release(state, held, keep=latest)
            result["state"] = self._hold(state, held, installed, latest)
            return result
        finally:
            # What the app page shows the owner about the offered update.
            state["last"] = {"latest": latest, "state": result.get("state", "error"), "at": int(time.time())}
            # Keep the file small: only the verdicts of the current app version.
            state["verdicts"] = {k: v for k, v in verdicts.items()
                                 if k.split("#", 1)[0].endswith("@" + self.app_version)}
            sdk = state.get("sdk")
            state["sdk"] = {self.app_version: sdk.get(self.app_version, {})} if isinstance(sdk, dict) else {}
            self._save(state)

    # held[version] = {"entity": id, "skipped": bool, "owner": bool}
    #   skipped: the app's skip took effect (seen as skipped_version == version)
    #   owner:   the owner cleared the app's skip; the app never skips it again
    def _hold(self, state: dict, held: dict, installed: str, latest: str) -> str:
        entity = self._entity(installed, latest)
        record = held.get(latest)
        if isinstance(record, dict) and record.get("owner"):
            return "released_by_owner"
        if entity is None:
            self._notify(state, f"not_held:{latest}", NOT_HELD, version=latest)
            return "held_unknown_entity"
        attributes = entity.get("attributes") or {}
        if attributes.get("skipped_version") == latest:
            if not isinstance(record, dict):
                return "skipped_by_owner"
            record["skipped"] = True
            self._notify(state, f"held:{latest}", HELD, version=latest, installed=installed)
            return "held"
        if isinstance(record, dict) and record.get("skipped"):
            # The app's skip was cleared by the owner, who wants this version anyway.
            record["owner"] = True
            self._dismiss(state)
            return "released_by_owner"
        if attributes.get("auto_update") is True:
            self._notify(state, f"not_held:{latest}", NOT_HELD, version=latest)
            return "auto_update_on"
        # Record the intent first, so a skip that lands after a timeout is still the app's.
        held[latest] = {"entity": entity["entity_id"], "skipped": False, "owner": False}
        self._save(state)
        self.supervisor.call_service("update", "skip", {"entity_id": entity["entity_id"]})
        held[latest]["skipped"] = True
        self._notify(state, f"held:{latest}", HELD, version=latest, installed=installed)
        return "held"

    def _dismiss(self, state: dict) -> None:
        if not state.get("notified"):
            return
        try:
            self.supervisor.dismiss(NOTIFICATION_ID)
            state.pop("notified", None)
        except Exception:  # noqa: BLE001 - try again next time
            pass

    def _release(self, state: dict, held: dict, keep: str | None) -> None:
        """Un-skip versions the app held that it no longer needs to hold."""
        for version, record in list(held.items()):
            if version == keep:
                continue
            if not isinstance(record, dict) or record.get("owner"):
                del held[version]
                continue
            try:
                current = self.supervisor.core_state(record.get("entity", ""))
                if current is None:
                    continue  # Core not ready; the skip may still be there
                if (current.get("attributes") or {}).get("skipped_version") == version:
                    self.supervisor.call_service("update", "clear_skipped", {"entity_id": record["entity"]})
            except Exception:  # noqa: BLE001 - try again next time
                continue
            del held[version]

