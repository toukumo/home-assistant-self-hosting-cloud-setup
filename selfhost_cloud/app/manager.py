"""Install, watch and repair the thin Cloud shim in a Home Assistant config.

Layout in the HA config directory:
  custom_components/cloud/   the shim (code from this app, assets kept by the shim)
  selfhost/                  cloud.json, jwt-public.pem, ca.pem, shim-status.json
  .selfhost-cloud/           install record, original configuration.yaml,
                             copies of the settings, removed or failed installs

Rules: never touch an existing Cloud login, never edit a configuration.yaml
that changed after install, restart Core at most once per Core version and
shim build, and leave Core running whenever something is uncertain.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import time

import yaml

from connection import SERVER_FIELDS, Connection, local_voice, parse, validate

OWN_MODULES = ("__init__.py", "selfhost_guard.py", "selfhost_login.py", "selfhost_voice.py",
               "selfhost_voice_bridge.py")
SETTINGS = ("cloud.json", "jwt-public.pem", "ca.pem")
NOTIFICATION_ID = "selfhost_cloud_app"
# Shim refusals the app cannot fix by rewriting files.
NEEDS_UPDATE = {"patch_point_missing", "patch_point_changed", "sdk_uses_aws", "sdk_dev_defaults"}
# Manifest fields the shim keeps equal to the built-in Cloud of the running Core
# (selfhost_guard.MANIFEST_FIELDS). An app update must not undo that sync.
SYNCED_MANIFEST_FIELDS = ("after_dependencies", "dependencies", "integration_type", "iot_class",
                          "single_config_entry")
NEEDS_CONFIG = {"cloud_mode", "api_server_mismatch"}


# Notification texts (en, ko, ja) by kind. needs_update and needs_config are
# not fixed by Repair, so they never tell the user to press it.
MESSAGES = {
    "needs_update": (
        "Home Assistant changed in a way this app does not support yet, so Cloud is paused to keep your login "
        "safe. Keep the Self-hosted Cloud app on automatic updates; a fixed version repairs Cloud by itself.",
        "Home Assistant이 이 앱이 아직 모르는 방식으로 바뀌어, 로그인을 보호하려고 Cloud를 잠시 멈췄습니다. "
        "Self-hosted Cloud 앱의 자동 업데이트를 켜 두면 고쳐진 버전이 스스로 Cloud를 복구합니다.",
        "Home Assistant がこのアプリの未対応の形で変わったため、ログインを守るため Cloud を一時停止しました。"
        "Self-hosted Cloud アプリの自動更新をオンにしておくと、修正版が自動で Cloud を復旧します。"),
    "needs_config": (
        "The cloud: section of configuration.yaml no longer matches your server. Open the Self-hosted Cloud "
        "app for details; nothing was changed.",
        "configuration.yaml의 cloud: 설정이 서버와 맞지 않습니다. Self-hosted Cloud 앱에서 자세한 내용을 "
        "확인하세요. 아무것도 바꾸지 않았습니다.",
        "configuration.yaml の cloud: 設定がサーバーと一致しません。Self-hosted Cloud アプリで詳細を確認して"
        "ください。何も変更していません。"),
    "cloud_disconnected": (
        "Home Assistant has not been connected to your Cloud server for about 15 minutes, so remote access, "
        "voice and backups may not work. Nothing needs changing in Home Assistant; if this lasts, tell your "
        "server administrator. This message goes away by itself when the connection returns.",
        "Home Assistant가 약 15분째 Cloud 서버에 연결되지 않아 원격 접속·음성·백업이 안 될 수 있습니다. "
        "Home Assistant에서 바꿀 것은 없습니다. 계속되면 서버 관리자에게 알려 주세요. 연결이 돌아오면 "
        "이 알림은 저절로 사라집니다.",
        "Home Assistant が約 15 分間 Cloud サーバーに接続できていないため、リモートアクセス・音声・バックアップが"
        "使えない場合があります。Home Assistant 側で変更することはありません。続く場合はサーバー管理者に"
        "連絡してください。接続が戻るとこの通知は自動で消えます。"),
    "server_update_needed": (
        "This Home Assistant expects Cloud services your server does not offer yet, so Cloud cannot connect. "
        "Nothing needs changing in Home Assistant; ask your server administrator to update the server.",
        "이 Home Assistant가 기대하는 Cloud 서비스를 서버가 아직 제공하지 않아 Cloud에 연결할 수 없습니다. "
        "Home Assistant에서 바꿀 것은 없습니다. 서버 관리자에게 서버 업데이트를 요청하세요.",
        "この Home Assistant が必要とする Cloud サービスをサーバーがまだ提供していないため、Cloud に接続できません。"
        "Home Assistant 側で変更することはありません。サーバー管理者にサーバーの更新を依頼してください。"),
    "needs_repair": (
        "Self-hosted Cloud needs attention. Open the app and press Repair.",
        "Self-hosted Cloud에 확인이 필요합니다. 앱을 열고 복구를 누르세요.",
        "Self-hosted Cloud の確認が必要です。アプリを開いて「修復」を押してください。"),
}


class Refused(Exception):
    """The request was refused before anything changed; reason is a stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read(path: Path, limit: int = 1024 * 1024) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise Refused("unsafe_file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(limit + 1)
    finally:
        os.close(fd)


def write(path: Path, data: bytes, like: Path | None = None) -> None:
    """Atomic replace; keeps mode and owner of `like` (the file replaced)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".selfhost-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if like is not None and like.exists():
            info = like.stat()
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            if (info.st_uid, info.st_gid) != (os.geteuid(), os.getegid()):
                os.chown(temporary, info.st_uid, info.st_gid)
        else:
            os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def append_cloud(text: str, fragment: str) -> str:
    """Append the cloud: block to a configuration.yaml that has none."""
    def root(source):
        try:
            documents = list(yaml.compose_all(source, Loader=yaml.BaseLoader))
        except (yaml.YAMLError, RecursionError):
            raise Refused("configuration_unreadable") from None
        if len(documents) != 1 or not isinstance(documents[0], yaml.MappingNode):
            raise Refused("configuration_unreadable")
        return documents[0]

    keys = []
    for key, _ in root(text).value:
        if not isinstance(key, yaml.ScalarNode) or key.value == "<<":
            raise Refused("configuration_unreadable")
        keys.append(key.value)
    if "cloud" in keys:
        raise Refused("cloud_configured")
    if len(keys) != len(set(keys)):
        raise Refused("configuration_unreadable")
    new = text.rstrip() + "\n\n" + fragment
    blocks = [value for key, value in root(new).value if key.value == "cloud"]
    if len(blocks) != 1 or not isinstance(blocks[0], yaml.MappingNode) or [
            k.value for k, _ in blocks[0].value] != ["mode", *SERVER_FIELDS]:
        raise Refused("configuration_unreadable")
    return new


class Manager:
    def __init__(self, config: Path, bundle: Path, data: Path, supervisor, app_version: str = "dev") -> None:
        self.config, self.bundle, self.data = Path(config), Path(bundle), Path(data)
        self.supervisor, self.app_version = supervisor, app_version
        self.lock = threading.Lock()
        self.shim = self.config / "custom_components/cloud"
        self.selfhost = self.config / "selfhost"
        self.journal = self.config / ".selfhost-cloud"
        self.record = self.journal / "install.json"
        manifest = json.loads((self.bundle / "manifest.json").read_text())
        self.shim_version = manifest["version"]
        digest = hashlib.sha256()
        for name in (*OWN_MODULES, "manifest.json"):
            digest.update(name.encode() + b"\0" + (self.bundle / name).read_bytes())
        self.build = digest.hexdigest()[:12]

    # ----- persistent app state (/data)
    def _load(self) -> dict:
        try:
            return json.loads((self.data / "watch.json").read_text())
        except (OSError, ValueError):
            return {"restarts": {}, "notified": {}}

    def _save(self, state: dict) -> None:
        write(self.data / "watch.json", json.dumps(state, indent=2).encode())

    def _event(self, state: str, **extra) -> dict:
        event = {"state": state, "at": now(), **extra}
        write(self.data / "last.json", json.dumps(event).encode())
        return event

    # ----- facts about the HA config
    def installed(self) -> bool:
        return self.record.is_file()

    def logged_in(self) -> bool:
        return (self.config / ".cloud/development_auth.json").exists()

    def existing_cloud(self) -> str | None:
        """Reason install must not proceed, or None."""
        if (self.config / ".selfhost-fresh-install-lock").exists():
            return "previous_setup_app"
        if self.shim.exists() or self.shim.is_symlink():
            return "custom_cloud_exists"
        if self.selfhost.exists() or self.selfhost.is_symlink():
            return "custom_cloud_exists"
        cloud_dir = self.config / ".cloud"
        if cloud_dir.is_symlink() or (cloud_dir.is_dir() and any(cloud_dir.iterdir())):
            return "cloud_login_exists"
        try:
            prefs = json.loads(read(self.config / ".storage/cloud"))
            if (prefs.get("data") or {}).get("username"):
                return "cloud_login_exists"
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, Refused):
            return "cloud_login_exists"
        return None

    def shim_status(self) -> dict | None:
        try:
            status = json.loads(read(self.selfhost / "shim-status.json", 16384))
            return status if isinstance(status, dict) else None
        except (OSError, ValueError, Refused):
            return None

    def kind(self) -> str | None:
        try:
            return json.loads(read(self.record, 16384)).get("kind", "fresh")
        except (OSError, ValueError, AttributeError, Refused):
            return None

    def summary(self) -> dict:
        state = self._load()
        try:
            last = json.loads((self.data / "last.json").read_text())
        except (OSError, ValueError):
            last = {}
        installed = self.installed()
        migration = None
        if not installed:
            _, reason = self._previous()
            migration = {"possible": reason is None, "reason": reason}
        server = None
        if installed:
            try:
                server = json.loads(read(self.record, 16384)).get("server")
            except (OSError, ValueError, AttributeError, Refused):
                server = None
        return {"installed": installed, "kind": self.kind() if installed else None,
                "server": server, "app": self.app_version,
                "logged_in": self.logged_in(), "migration": migration,
                "shim_version": self.shim_version, "build": self.build,
                "shim": self.shim_status(), "last": last,
                "voice": self.voice() if installed else None,
                "restarts": state.get("restarts", {})}

    # ----- local voice (Wyoming STT/TTS the shim uses for Cloud voice)
    def voice(self) -> dict | None:
        try:
            value = json.loads(read(self.journal / "settings/cloud.json", 8192)).get("local_voice")
            return value if isinstance(value, dict) else None
        except (OSError, ValueError, AttributeError, Refused):
            return None

    def set_voice(self, config) -> dict:
        """Change or clear local_voice; Core restarts once (manual action)."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if not self.installed():
                raise Refused("not_installed")
            if self.supervisor.busy():
                # The shim reads voice settings at start; never save without the restart.
                raise Refused("busy_backup")
            if config:
                try:
                    voice = dict(local_voice(config))
                except ValueError:
                    raise Refused("bad_voice") from None
            else:
                voice = None
            stored = self.journal / "settings/cloud.json"
            before = read(stored, 8192)
            data = json.loads(before)
            if data.get("local_voice") == voice:
                return self._event("voice_unchanged")
            if voice:
                data["local_voice"] = voice
            else:
                data.pop("local_voice", None)
            after = (json.dumps(data, indent=2) + "\n").encode()
            live = self.selfhost / "cloud.json"
            live_before = read(live, 8192) if live.is_file() else None
            try:
                self.supervisor.check_config()
            except Exception:  # noqa: BLE001 - nothing written yet
                raise Refused("check_failed") from None

            def put_back() -> None:
                write(stored, before)
                if live_before is not None:
                    write(live, live_before)

            # Saved settings and the restart that loads them go together.
            try:
                write(stored, after)
                write(live, after)
                self.supervisor.restart_core()
            except Exception:  # noqa: BLE001
                put_back()
                raise Refused("restart_failed") from None
            state = self._load()
            state["last_restart"] = now()
            self._save(state)
            return self._event("voice_saved_restarting")
        finally:
            self.lock.release()

    # ----- move an older self-hosted copy (47-file custom_components/cloud)
    def _previous(self) -> tuple[Connection | None, str | None]:
        """The older copy's connection, or the reason it cannot be moved."""
        old = self.shim
        if old.is_symlink() or not (old / "local_auth.py").is_file() or not (old / "selfhost.json").is_file():
            return None, "no_previous_copy"
        try:
            info = json.loads(read(old / "selfhost.json", 16384))
            if not isinstance(info, dict):
                return None, "unknown_layout"
            if info.get("ca") != "/config/selfhost/ca.pem" or info.get("jwt_public") != "/config/selfhost/jwt-public.pem":
                return None, "unknown_layout"
            connection = validate(info.get("url"), read(self.selfhost / "ca.pem", 65536),
                                  read(self.selfhost / "jwt-public.pem", 16384))
            if "local_voice" in info:
                # The shim answers Cloud voice with the same local services.
                connection = replace(connection, voice=local_voice(info["local_voice"]))
            text = read(self.config / "configuration.yaml").decode("utf-8")
            documents = list(yaml.compose_all(text, Loader=yaml.BaseLoader))
        except (OSError, ValueError, UnicodeError, yaml.YAMLError, Refused):
            return None, "unknown_layout"
        if len(documents) != 1 or not isinstance(documents[0], yaml.MappingNode):
            return None, "unknown_layout"
        blocks = [value for key, value in documents[0].value if getattr(key, "value", None) == "cloud"]
        if len(blocks) != 1 or not isinstance(blocks[0], yaml.MappingNode):
            return None, "unknown_layout"
        cloud = {getattr(k, "value", None): getattr(v, "value", None) for k, v in blocks[0].value}
        if cloud.get("mode") != "development" or cloud.get("api_server") != connection.host:
            return None, "unknown_layout"
        return connection, None

    def migrate(self) -> dict:
        """Replace the older copy with the shim; login and configuration.yaml stay."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if self.installed():
                raise Refused("already_installed")
            connection, reason = self._previous()
            if reason:
                raise Refused(reason)
            current = read(self.config / "configuration.yaml")
            if self.journal.exists():
                self._archive_journal("previous")
            self._write_record(connection, current, current, kind="migrated")
            (self.journal / "previous").mkdir()
            os.rename(self.shim, self.journal / "previous/cloud")
            with tempfile.TemporaryDirectory(dir=self.config, prefix=".selfhost-stage-") as tmp:
                shutil.copytree(self.bundle, Path(tmp) / "cloud", ignore=shutil.ignore_patterns("__pycache__"))
                os.rename(Path(tmp) / "cloud", self.shim)
            write(self.selfhost / "cloud.json", connection.settings())
            try:
                self.supervisor.check_config()
            except Exception:  # noqa: BLE001
                self._undo_files()
                self._event("migration_failed_restored")
                raise Refused("check_failed") from None
            self._event("migrated_restarting")
            self.supervisor.restart_core()
            return self._event("migrated")
        finally:
            self.lock.release()

    def undo(self) -> dict:
        """Put the older copy back; the Cloud login is shared and stays."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if self.kind() != "migrated" or not (self.journal / "previous/cloud").is_dir():
                raise Refused("nothing_to_undo")
            self._undo_files()
            self.supervisor.check_config()
            self.supervisor.restart_core()
            return self._event("undone_restarting")
        finally:
            self.lock.release()

    def _undo_files(self) -> None:
        keep = self.journal / f"undone-{int(time.time())}"
        keep.mkdir()
        if self.shim.exists():
            os.rename(self.shim, keep / "cloud")
        os.rename(self.journal / "previous/cloud", self.shim)
        os.rmdir(self.journal / "previous")
        for name in ("cloud.json", "shim-status.json"):
            if (self.selfhost / name).exists():
                os.rename(self.selfhost / name, keep / name)
        os.rename(self.record, keep / "install.json")

    # ----- install / remove
    def install(self, data: bytes) -> dict:
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            connection = parse(data) if isinstance(data, bytes) else parse(json.dumps(data).encode())
            if self.installed():
                raise Refused("already_installed")
            if reason := self.existing_cloud():
                raise Refused(reason)
            path = self.config / "configuration.yaml"
            original = read(path)
            new = append_cloud(original.decode("utf-8"), connection.fragment()).encode("utf-8")
            if self.journal.exists():
                self._archive_journal("previous")
            self._write_record(connection, original, new)
            self._publish(connection)
            if read(path) != original:
                self._rollback(new, "configuration_changed")
                raise Refused("configuration_changed")
            write(path, new, like=path)
            try:
                self.supervisor.check_config()
            except Exception:  # noqa: BLE001 - restore and keep Core running
                self._rollback(new, "check_failed")
                self._event("install_failed_restored")
                raise Refused("check_failed") from None
            self._event("installed_restarting")
            self.supervisor.restart_core()
            return self._event("installed_login_next")
        finally:
            self.lock.release()

    def _write_record(self, connection: Connection, original: bytes, new: bytes, kind: str = "fresh") -> None:
        self.journal.mkdir(mode=0o700, exist_ok=True)
        write(self.journal / "configuration.yaml.original", original)
        for name, value in zip(SETTINGS, (connection.settings(), connection.jwt_public, connection.ca)):
            write(self.journal / "settings" / name, value)
        write(self.record, (json.dumps({
            "schema": 1, "kind": kind, "app": self.app_version, "shim": self.shim_version,
            "original_sha256": sha256(original), "installed_sha256": sha256(new),
            "server": connection.url, "installed_at": now()}, indent=2) + "\n").encode())

    def _publish(self, connection: Connection) -> None:
        with tempfile.TemporaryDirectory(dir=self.config, prefix=".selfhost-stage-") as tmp:
            staged = Path(tmp) / "cloud"
            shutil.copytree(self.bundle, staged, ignore=shutil.ignore_patterns("__pycache__"))
            settings = Path(tmp) / "selfhost"
            settings.mkdir()
            for name in SETTINGS:
                shutil.copyfile(self.journal / "settings" / name, settings / name)
            (self.config / "custom_components").mkdir(exist_ok=True)
            os.rename(staged, self.shim)
            os.rename(settings, self.selfhost)

    def _archive_journal(self, label: str) -> Path:
        target = self.config / f".selfhost-cloud-{label}-{int(time.time())}"
        os.rename(self.journal, target)
        return target

    def _rollback(self, new: bytes, label: str) -> None:
        path = self.config / "configuration.yaml"
        original = read(self.journal / "configuration.yaml.original")
        if read(path) == new:
            write(path, original, like=path)
        keep = self.journal / f"{label}-{int(time.time())}"
        keep.mkdir()
        for source in (self.shim, self.selfhost):
            if source.exists():
                os.rename(source, keep / source.name)
        os.rename(self.record, keep / "install.json")

    def remove(self) -> dict:
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if not self.installed():
                raise Refused("not_installed")
            if self.kind() == "migrated":
                raise Refused("use_undo")
            if self.logged_in():
                raise Refused("logged_in")
            record = json.loads(read(self.record))
            path = self.config / "configuration.yaml"
            current = sha256(read(path))
            if current not in (record["installed_sha256"], record["original_sha256"]):
                raise Refused("configuration_changed")
            keep = self.journal / f"removed-{int(time.time())}"
            keep.mkdir()
            if current == record["installed_sha256"]:
                write(path, read(self.journal / "configuration.yaml.original"), like=path)
            for source in (self.shim, self.selfhost):
                if source.exists():
                    os.rename(source, keep / source.name)
            os.rename(self.record, keep / "install.json")
            self.supervisor.check_config()
            self.supervisor.restart_core()
            return self._event("removed_restarting")
        finally:
            self.lock.release()

    # ----- watch and repair
    def ensure_files(self) -> list[str]:
        """Put back what the app owns; the shim keeps aliases and assets."""
        changed = []
        if self.shim.is_symlink() or self.selfhost.is_symlink():
            raise Refused("unsafe_file")
        if not self.shim.is_dir():
            shutil.copytree(self.bundle, self.shim, ignore=shutil.ignore_patterns("__pycache__"))
            changed.append("custom_components/cloud")
        for name in OWN_MODULES:
            target, source = self.shim / name, (self.bundle / name).read_bytes()
            if not target.is_file() or target.read_bytes() != source:
                write(target, source)
                changed.append(name)
        manifest = self.shim / "manifest.json"
        try:
            live = json.loads(manifest.read_text())
            current = live.get("version")
        except (OSError, ValueError, AttributeError):
            live, current = None, None
        if current != self.shim_version:
            new = json.loads((self.bundle / "manifest.json").read_text())
            if isinstance(live, dict):
                # Keep what the shim synced to this Core; take the rest from the bundle.
                for field in SYNCED_MANIFEST_FIELDS:
                    if field in live:
                        new[field] = live[field]
                    else:
                        new.pop(field, None)
            write(manifest, (json.dumps(new, indent=2) + "\n").encode())
            changed.append("manifest.json")
        alias = (self.bundle / "tts.py").read_bytes()
        for path in self.shim.glob("*.py"):
            if path.name not in OWN_MODULES and path.read_bytes() != alias:
                write(path, alias)
                changed.append(path.name)
        for name in SETTINGS:
            target, source = self.selfhost / name, read(self.journal / "settings" / name)
            if not target.is_file() or target.read_bytes() != source:
                write(target, source)
                changed.append(f"selfhost/{name}")
        return changed

    def tick(self) -> dict:
        """One watch pass; called every few minutes."""
        if not self.lock.acquire(blocking=False):
            return {"state": "busy"}
        try:
            if not self.installed():
                return self._event("not_installed")
            if not self.supervisor.core_running():
                return self._event("core_not_running")
            version = self.supervisor.core_version()
            state = self._load()
            changed = self.ensure_files()
            status = self.shim_status()
            if changed:
                return self._restart_once(state, version, "files", changed)
            if status and status.get("core") == version and status.get("shim") != self.shim_version:
                # An older shim is still loaded (an app update whose restart was
                # deferred or refused). Retry; _restart_once keeps the once-per-build limit.
                return self._restart_once(state, version, "upgrade", [status.get("shim")])
            if not status or status.get("core") != version or status.get("shim") != self.shim_version:
                # The shim has not run on this Core yet; give it one more pass.
                seen = state.setdefault("waiting", {})
                key = f"{version}:{self.build}"
                seen[key] = seen.get(key, 0) + 1
                self._save(state)
                if seen[key] >= 3:
                    self._notify(state, "shim_not_loaded")
                    return self._event("shim_not_loaded")
                return self._event("waiting_for_shim")
            if status.get("state") == "failed_closed":
                reason = status.get("reason", "")
                kind = ("needs_update" if reason in NEEDS_UPDATE else
                        "needs_config" if reason in NEEDS_CONFIG else "needs_repair")
                self._notify(state, kind, reason)
                return self._event(kind, reason=reason)
            last = state.get("last_restart", "")
            if status.get("restart_needed") and status.get("updated", "") > last:
                return self._restart_once(state, version, "shim_request", status["restart_needed"])
            if status.get("state") == "running":
                missing = status.get("server_missing")
                if isinstance(missing, list) and missing:
                    # The SDK rejects the server's whole service list; only a
                    # server update fixes this, so nothing restarts here.
                    reason = ",".join(str(name) for name in missing)[:200]
                    self._notify(state, "server_update_needed", reason)
                    return self._event("server_update_needed", reason=reason)
                if self._offline(status):
                    state["offline"] = state.get("offline", 0) + 1
                    self._save(state)
                    if state["offline"] >= 3:
                        self._notify(state, "cloud_disconnected")
                    return self._event("cloud_disconnected", passes=state["offline"])
                if state.get("notified") or state.get("odd") or state.get("offline"):
                    state["notified"], state["odd"], state["offline"] = {}, 0, 0
                    self._save(state)
                    self._safe(self.supervisor.dismiss, NOTIFICATION_ID)
                return self._event("ok")
            if status.get("state") == "builtin_setup_failed":
                # Home Assistant's own Cloud did not start on this Core: an app
                # update is needed; restarting or Repair cannot fix it.
                reason = f"builtin_setup_failed:{status.get('reason', '')}"
                self._notify(state, "needs_update", reason)
                return self._event("needs_update", reason=reason)
            state["odd"] = state.get("odd", 0) + 1
            self._save(state)
            if state["odd"] >= 3:
                self._notify(state, "needs_update", f"unknown_shim_state:{status.get('state')}")
            return self._event("unknown_shim_state", shim=status.get("state"))
        finally:
            self.lock.release()

    @staticmethod
    def _offline(status: dict) -> bool:
        """Signed in, but the Cloud connection is down or the shim went quiet."""
        if status.get("logged_in") is not True:
            return False
        if status.get("iot_connected") is False:
            return True
        beat = status.get("heartbeat")
        if not isinstance(beat, str):
            return False
        try:
            age = datetime.now(UTC) - datetime.fromisoformat(beat)
        except ValueError:
            return False
        return age.total_seconds() > 20 * 60

    def repair(self) -> dict:
        """User pressed Repair: put files back and restart once more."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if not self.installed():
                raise Refused("not_installed")
            changed = self.ensure_files()
            state = self._load()
            state["notified"] = {}
            return self._restart_once(state, self.supervisor.core_version(), "manual", changed, manual=True)
        finally:
            self.lock.release()

    def _restart_once(self, state: dict, version: str, why: str, detail, manual: bool = False) -> dict:
        key = f"{version}:{self.build}"
        restarts = state.setdefault("restarts", {})
        # A shim request (new aliases or manifest for this Core) may follow the
        # restart that loaded new files; nothing else gets a second try.
        limit = 2 if why == "shim_request" else 1
        if restarts.get(key, 0) >= limit and not manual:
            self._notify(state, "repair_limit", why)
            return self._event("repair_limit", why=why)
        if self.supervisor.busy():
            return self._event("restart_deferred_busy", why=why)
        try:
            self.supervisor.check_config()
        except Exception:  # noqa: BLE001
            self._notify(state, "check_failed", why)
            return self._event("check_failed", why=why)
        restarts[key] = restarts.get(key, 0) + 1
        state["last_restart"] = now()
        self._save(state)
        self.supervisor.restart_core()
        return self._event("restarted", why=why, detail=detail)

    def _notify(self, state: dict, kind: str, reason: str = "") -> None:
        notified = state.setdefault("notified", {})
        if notified.get(kind) == reason:
            return
        notified[kind] = reason
        self._save(state)
        text = MESSAGES.get(kind, MESSAGES["needs_repair"])
        self._safe(self.supervisor.notify, "Self-hosted Cloud",
                   "\n\n".join(text) + f"\n\n(code: {kind}{':' + reason if reason else ''})", NOTIFICATION_ID)

    @staticmethod
    def _safe(call, *args) -> None:
        try:
            call(*args)
        except Exception:  # noqa: BLE001 - notifications are best effort
            pass
