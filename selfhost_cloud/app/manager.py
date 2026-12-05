"""Install, watch and repair the thin Cloud shim in a Home Assistant config.

Layout in the HA config directory:
  custom_components/cloud/   the shim (code from this app, assets kept by the shim)
  selfhost/                  cloud.json, jwt-public.pem, ca.pem, shim-status.json
  .selfhost-cloud/           install record, original configuration.yaml,
                             copies of the settings, removed or failed installs;
                             paused/ while the official Home Assistant Link is used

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
import re
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import time

import yaml

from connection import SERVER_FIELDS, Connection, local_voice, parse, validate

OWN_MODULES = ("__init__.py", "selfhost_guard.py", "selfhost_login.py", "selfhost_rules.py", "selfhost_ui.py",
               "selfhost_voice.py", "selfhost_voice_bridge.py")
# Shim files that are not Python modules (the Link screen adapter); put back like the modules.
OWN_ASSETS = ("selfhost-link-ui.js",)
SETTINGS = ("cloud.json", "jwt-public.pem", "ca.pem")
NOTIFICATION_ID = "selfhost_cloud_app"
# Shim refusals the app cannot fix by rewriting files. Any refusal not listed
# here or in NEEDS_CONFIG / NEEDS_REPAIR also counts as needing an app update.
NEEDS_UPDATE = {"patch_point_missing", "patch_point_changed", "sdk_uses_aws", "sdk_dev_defaults"}
# Refusals the app's own file check (ensure_files) and Repair can fix.
NEEDS_REPAIR = {"settings_missing", "settings_invalid"}
# Never install or go back to these Core versions (also in update_gate).
BLOCKED = frozenset({"2026.11.2"})
# Shim warnings that mean a feature is limited, worth telling the owner.
NOTICE_WARNINGS = ("unsupported_cognito_calls", "sdk_file_unreadable", "alexa_hook_unavailable",
                   "notification_unavailable", "sync_failed")
# Longest a "Go back" may take (backup, download, start) before the app stops waiting for it.
ROLLBACK_SECONDS = 2 * 3600
# Waiting passes (INTERVAL apart) before "Home Assistant did not load Cloud".
SHIM_WAIT_PASSES = 6


def core_version_tuple(value) -> tuple[int, int, int] | None:
    """(year, month, patch) of a release like 2026.12.0; None for betas or anything else."""
    parts = str(value).split(".")
    if len(parts) != 3 or not all(part.isdigit() and len(part) <= 4 for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])
# Manifest fields the shim keeps equal to the built-in Cloud of the running Core
# (selfhost_guard.MANIFEST_FIELDS). An app update must not undo that sync.
SYNCED_MANIFEST_FIELDS = ("after_dependencies", "dependencies", "integration_type", "iot_class",
                          "name", "single_config_entry")
NEEDS_CONFIG = {"cloud_mode", "api_server_mismatch"}


# Notification texts (en, ko, ja) by kind. needs_update and needs_config are
# not fixed by Repair, so they never tell the user to press it.
MESSAGES = {
    "needs_update": (
        "Home Assistant changed in a way this app does not support, so Link is paused to keep your login "
        "safe. Home Assistant itself keeps working. Link stays off until a newer Self-hosted Link app "
        "supports this version (automatic updates install it if one is released).",
        "Home Assistant가 이 앱이 지원하지 않는 방식으로 바뀌어, 로그인을 보호하려고 Link를 멈췄습니다. "
        "Home Assistant 자체는 그대로 동작합니다. 이 버전을 지원하는 새 Self-hosted Link 앱이 나오기 전까지 "
        "Link는 꺼져 있습니다(새 앱이 나오면 자동 업데이트가 설치합니다).",
        "Home Assistant がこのアプリの未対応の形で変わったため、ログインを守るため Link を停止しました。"
        "Home Assistant 自体はそのまま動作します。このバージョンに対応した新しい Self-hosted Link アプリが出るまで "
        "Link はオフのままです(出た場合は自動更新でインストールされます)。"),
    "needs_config": (
        "The cloud: section of configuration.yaml no longer matches your server. Open the Self-hosted Link "
        "app for details; nothing was changed.",
        "configuration.yaml의 cloud: 설정이 서버와 맞지 않습니다. Self-hosted Link 앱에서 자세한 내용을 "
        "확인하세요. 아무것도 바꾸지 않았습니다.",
        "configuration.yaml の cloud: 設定がサーバーと一致しません。Self-hosted Link アプリで詳細を確認して"
        "ください。何も変更していません。"),
    "cloud_disconnected": (
        "Home Assistant has not been connected to your Link server for about 15 minutes, so remote access, "
        "voice and backups may not work. Nothing needs changing in Home Assistant. First check that your home "
        "internet works. If it does and you run the server yourself, sign in to your cloud provider's console "
        "(for example cloud.oracle.com > Compute > Instances): if the server shows Stopped, press Start; it "
        "reconnects by itself a few minutes later. Otherwise tell your server administrator. This message goes "
        "away by itself when the connection returns.",
        "Home Assistant가 약 15분째 Link 서버에 연결되지 않아 원격 접속·음성·백업이 안 될 수 있습니다. "
        "Home Assistant에서 바꿀 것은 없습니다. 먼저 집 인터넷이 되는지 확인하세요. 인터넷이 되고 서버를 직접 "
        "운영한다면, 클라우드 콘솔(예: cloud.oracle.com > 컴퓨트 > 인스턴스)에 로그인해 서버가 '중지됨'이면 "
        "'시작'을 누르세요. 몇 분 뒤 저절로 다시 연결됩니다. 아니면 서버 관리자에게 알려 주세요. 연결이 "
        "돌아오면 이 알림은 저절로 사라집니다.",
        "Home Assistant が約 15 分間 Link サーバーに接続できていないため、リモートアクセス・音声・バックアップが"
        "使えない場合があります。Home Assistant 側で変更することはありません。まず自宅のインターネットが使えるか"
        "確認してください。使えてサーバーを自分で運用している場合は、クラウドのコンソール(例: cloud.oracle.com > "
        "コンピュート > インスタンス)にログインし、サーバーが「停止済み」なら「起動」を押してください。数分後に"
        "自動で再接続します。それ以外はサーバー管理者に連絡してください。接続が戻るとこの通知は自動で消えます。"),
    "server_update_needed": (
        "Your Link server does not list some newer Link services this Home Assistant knows. Home Assistant "
        "then uses its default addresses on your server for every Link service, so most things keep working. "
        "Nothing needs changing in Home Assistant; the server usually updates itself, otherwise tell your "
        "server administrator.",
        "이 Home Assistant가 아는 새 Link 서비스 일부를 서버가 아직 알려 주지 않습니다. 이때 Home Assistant는 "
        "모든 Link 서비스에 서버의 기본 주소를 쓰므로 대부분은 계속 동작합니다. Home Assistant에서 바꿀 것은 "
        "없습니다. 서버는 보통 스스로 갱신되며, 계속되면 서버 관리자에게 알려 주세요.",
        "この Home Assistant が知っている新しい Link サービスの一部を、サーバーがまだ案内していません。この場合 "
        "Home Assistant はすべての Link サービスにサーバーの既定アドレスを使うので、ほとんどは動作し続けます。"
        "Home Assistant 側で変更することはありません。サーバーは通常自動で更新されます。続く場合はサーバー管理者に"
        "連絡してください。"),
    "shim_not_loaded": (
        "Home Assistant did not load the Self-hosted Link connection after an update, so Link is off. "
        "Nothing is lost and Home Assistant itself keeps working. Link stays off until a newer Self-hosted "
        "Link app supports this version (automatic updates install it if one is released).",
        "업데이트 뒤 Home Assistant가 Self-hosted Link 연결을 불러오지 않아 Link가 꺼져 있습니다. 잃은 것은 "
        "없고 Home Assistant 자체는 그대로 동작합니다. 이 버전을 지원하는 새 Self-hosted Link 앱이 나오기 "
        "전까지 Link는 꺼져 있습니다(새 앱이 나오면 자동 업데이트가 설치합니다).",
        "更新後に Home Assistant が Self-hosted Link 接続を読み込まなかったため、Link はオフです。失われた"
        "ものはなく、Home Assistant 自体はそのまま動作します。このバージョンに対応した新しい Self-hosted Link "
        "アプリが出るまで Link はオフのままです(出た場合は自動更新でインストールされます)。"),
    "repair_limit": (
        "Self-hosted Link restarted Home Assistant once to fix a problem, and it is still there, so it will "
        "not restart again by itself. Home Assistant itself keeps working, and Link may still be running. To "
        "try once more, open the Self-hosted Link app and press Repair. If that does not help, a newer "
        "Self-hosted Link app is needed (automatic updates install it if one is released).",
        "Self-hosted Link가 문제를 고치려고 Home Assistant를 한 번 재시작했지만 문제가 남아 있어, 더는 스스로 "
        "재시작하지 않습니다. Home Assistant 자체는 그대로 동작하고 Link도 동작 중일 수 있습니다. 한 번 더 "
        "시도하려면 Self-hosted Link 앱에서 복구를 누르세요. 그래도 안 되면 새 Self-hosted Link 앱이 필요합니다"
        "(새 앱이 나오면 자동 업데이트가 설치합니다).",
        "Self-hosted Link は問題を直すため Home Assistant を一度再起動しましたが、問題が残っているため、これ以上"
        "自動では再起動しません。Home Assistant 自体はそのまま動作し、Link も動作している場合があります。もう一度"
        "試すには Self-hosted Link アプリで「修復」を押してください。それでも直らない場合は新しい Self-hosted Link "
        "アプリが必要です(出た場合は自動更新でインストールされます)。"),
    "check_failed": (
        "Home Assistant's configuration check fails, so nothing was restarted. Settings > System > Repairs "
        "and the log show why.",
        "Home Assistant 설정 검사가 실패해 아무것도 재시작하지 않았습니다. 설정 > 시스템 > 수리 항목과 로그에서 "
        "이유를 볼 수 있습니다.",
        "Home Assistant の設定チェックが失敗したため、何も再起動していません。設定 > システム > 修理 とログで"
        "理由を確認できます。"),
    "logged_out": (
        "Link is signed out. Sign in again under Settings > Home Assistant Link "
        "(called Home Assistant Cloud before 2026.12).",
        "Link에서 로그아웃됐습니다. 설정 > Home Assistant Link(2026.12 이전 이름 Home Assistant Cloud)에서 "
        "다시 로그인하세요.",
        "Link からログアウトしました。設定 > Home Assistant Link(2026.12 より前は Home Assistant Cloud)で"
        "再ログインしてください。"),
    "degraded": (
        "Link is running, but a small part is limited because Home Assistant changed (for example "
        "account sign-up or the connection status in this app). Remote access, voice and backups keep "
        "working; nothing needs doing. A newer Self-hosted Link app would lift the limit (automatic updates "
        "install it if one is released).",
        "Link는 동작하지만 Home Assistant가 바뀌어 일부(예: 계정 가입, 이 앱의 연결 상태 표시)가 제한됩니다. "
        "원격 접속·음성·백업은 그대로 동작하니 할 일은 없습니다. 새 Self-hosted Link 앱이 나오면 제한이 "
        "풀립니다(자동 업데이트가 설치합니다).",
        "Link は動作していますが、Home Assistant が変わったため一部(アカウント登録、このアプリの接続状態表示など)"
        "が制限されています。リモートアクセス・音声・バックアップは動作するので、することはありません。新しい "
        "Self-hosted Link アプリが出ると制限が解除されます(自動更新でインストールされます)。"),
    "voice_off": (
        "Link speech through your own voice services is off because Home Assistant changed. Remote access "
        "and login keep working. A newer Self-hosted Link app would turn it back on (automatic updates "
        "install it if one is released).",
        "Home Assistant가 바뀌어 집 음성 서비스로 가는 Link 음성이 꺼졌습니다. 원격 접속과 로그인은 그대로입니다. "
        "새 Self-hosted Link 앱이 나오면 다시 켜집니다(자동 업데이트가 설치합니다).",
        "Home Assistant が変わったため、自宅の音声サービスへの Link 音声がオフになりました。リモートアクセスと"
        "ログインはそのままです。新しい Self-hosted Link アプリが出ると元に戻ります(自動更新でインストールされます)。"),
    "voice_settings": (
        "The saved voice service addresses are not valid, so Link speech through your own voice services is "
        "off. Open the Self-hosted Link app and enter them again.",
        "저장된 음성 서비스 주소가 올바르지 않아 집 음성 서비스로 가는 Link 음성이 꺼졌습니다. Self-hosted Link "
        "앱에서 다시 입력하세요.",
        "保存された音声サービスのアドレスが正しくないため、自宅の音声サービスへの Link 音声がオフです。"
        "Self-hosted Link アプリで入力し直してください。"),
    "new_feature_unsupported": (
        "A newer Link feature of this Home Assistant is not offered by your server yet; everything else "
        "works. It becomes available when the server supports it.",
        "이 Home Assistant의 새 Link 기능 일부를 서버가 아직 제공하지 않습니다. 나머지는 모두 동작합니다. "
        "서버가 지원하면 쓸 수 있게 됩니다.",
        "この Home Assistant の新しい Link 機能の一部はまだサーバーが提供していません。ほかはすべて動作します。"
        "サーバーが対応すると使えるようになります。"),
    "server_foreign": (
        "Your Link server lists another host for some Link services, so Home Assistant sends its Link "
        "sign-in there too. If your server administrator did not set this up on purpose, tell them.",
        "Link 서버가 일부 Link 서비스에 다른 호스트를 알려 주어, Home Assistant가 Link 로그인 정보도 그곳으로 "
        "보냅니다. 서버 관리자가 일부러 설정한 것이 아니라면 알려 주세요.",
        "Link サーバーが一部の Link サービスに別のホストを案内しているため、Home Assistant は Link の"
        "ログイン情報もそこへ送ります。サーバー管理者が意図して設定したものでなければ、伝えてください。"),
    "switch_stuck": (
        "Self-hosted Link could not finish switching between the official Home Assistant Link and "
        "Self-hosted Link. It tries again by itself about once an hour. If configuration.yaml was edited "
        "meanwhile, check it for a top-level key that appears twice, a << merge key or a second --- document.",
        "Self-hosted Link가 공식 Home Assistant Link와 Self-hosted Link 사이의 전환을 끝내지 못했습니다. "
        "약 한 시간마다 스스로 다시 시도합니다. 그사이 configuration.yaml을 고쳤다면 최상위 키가 두 번 나오거나 "
        "<< 병합 키나 두 번째 --- 문서가 있는지 확인하세요.",
        "Self-hosted Link は公式の Home Assistant Link と Self-hosted Link の切り替えを完了できませんでした。"
        "約 1 時間ごとに自動で再試行します。その間に configuration.yaml を編集した場合は、最上位のキーの重複、"
        "<< マージキー、2 つ目の --- ドキュメントがないか確認してください。"),
    "needs_repair": (
        "Self-hosted Link needs attention. Open the app and press Repair.",
        "Self-hosted Link에 확인이 필요합니다. 앱을 열고 복구를 누르세요.",
        "Self-hosted Link の確認が必要です。アプリを開いて「修復」を押してください。"),
}
# Added to "wait for an app update" notices when Supervisor already has one.
APP_UPDATE = (
    "A newer Self-hosted Link app is available but not installed yet: open Settings > Apps > "
    "Self-hosted Link and press Update.",
    "새 Self-hosted Link 앱이 나왔지만 아직 설치되지 않았습니다. 설정 > 앱 > Self-hosted Link에서 업데이트를 "
    "누르세요.",
    "新しい Self-hosted Link アプリがありますが、まだインストールされていません。設定 > アプリ > "
    "Self-hosted Link で更新を押してください。")
# Added when Link worked on an earlier Core this app recorded.
ROLLBACK = (
    "To get Link back now, open the Self-hosted Link app and press \"Go back to {version}\" "
    "(a backup is made first).",
    "지금 Link를 되살리려면 Self-hosted Link 앱에서 \"{version}(으)로 되돌리기\"를 누르세요(먼저 백업합니다).",
    "今すぐ Link を戻すには、Self-hosted Link アプリで「{version} に戻す」を押してください(先にバックアップします)。")
UPDATE_KINDS = ("needs_update", "shim_not_loaded", "repair_limit", "degraded", "voice_off")
# Cloud is down and only a newer app can bring it back: install that app as soon
# as Supervisor offers it, instead of waiting for Supervisor's own auto-update
# (which skips releases younger than a day and runs every 16 hours).
FAST_UPDATE_EVENTS = frozenset({"needs_update", "shim_not_loaded", "repair_limit"})
APP_UPDATE_ENTITY = "update.self_hosted_cloud_update"


class Refused(Exception):
    """The request was refused before anything changed; reason is a stable code.

    One exception: restart_needed reports a change that was made, after which
    the configuration check or the restart of Home Assistant failed.
    """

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


def _yaml_root(source: str):
    try:
        documents = list(yaml.compose_all(source, Loader=yaml.BaseLoader))
    except (yaml.YAMLError, RecursionError):
        raise Refused("configuration_unreadable") from None
    if len(documents) != 1 or not isinstance(documents[0], yaml.MappingNode):
        raise Refused("configuration_unreadable")
    return documents[0]


def _top_keys(source: str) -> list[str]:
    keys = []
    for key, _ in _yaml_root(source).value:
        if not isinstance(key, yaml.ScalarNode) or key.value == "<<":
            raise Refused("configuration_unreadable")
        keys.append(key.value)
    if len(keys) != len(set(keys)):
        raise Refused("configuration_unreadable")
    return keys


def split_cloud(text: str) -> tuple[str, str]:
    """configuration.yaml without its top-level cloud: block, and that block."""
    keys = _top_keys(text)
    if keys.count("cloud") != 1:
        raise Refused("configuration_unreadable")
    entries = [(k, v) for k, v in _yaml_root(text).value if k.value == "cloud"]
    key, value = entries[0]
    if key.start_mark.column != 0:
        raise Refused("configuration_unreadable")
    last = value
    while True:  # the deepest last value ends the block (a mapping's own end mark runs on)
        if isinstance(last, yaml.MappingNode) and last.value and last.flow_style is not True:
            last = last.value[-1][1]
        elif isinstance(last, yaml.SequenceNode) and last.value and last.flow_style is not True:
            last = last.value[-1]
        else:
            break
    end = last.end_mark.line + (1 if last.end_mark.column else 0)
    lines = text.splitlines(keepends=True)
    start = key.start_mark.line
    while start > 0 and not lines[start - 1].strip():
        start -= 1  # the blank lines append_cloud put before the block
    block = "".join(lines[key.start_mark.line:end])
    rest = "".join(lines[:start] + lines[end:])
    if _top_keys(rest) != [k for k in keys if k != "cloud"] or not block.startswith("cloud:"):
        raise Refused("configuration_unreadable")
    return rest, block


def append_cloud(text: str, fragment: str) -> str:
    """Append the cloud: block to a configuration.yaml that has none."""
    if "cloud" in _top_keys(text):
        raise Refused("cloud_configured")
    new = text.rstrip() + "\n\n" + fragment
    blocks = [value for key, value in _yaml_root(new).value if key.value == "cloud"]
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
        for name in (*OWN_MODULES, *OWN_ASSETS, "manifest.json"):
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
        try:
            core_update = json.loads((self.data / "gate.json").read_text()).get("last")
        except (OSError, ValueError, AttributeError):
            core_update = None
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
                "paused": installed and self.paused(),
                "server": server, "app": self.app_version,
                "logged_in": self.logged_in(), "migration": migration,
                "shim_version": self.shim_version, "build": self.build,
                "shim": self.shim_status(), "last": last,
                "voice": self.voice() if installed else None,
                "restarts": state.get("restarts", {}),
                "rollback": self.rollback_target(state) if installed else None,
                "core_update": core_update if isinstance(core_update, dict) else None,
                "last_good": [item.get("core") for item in state.get("last_good", []) if isinstance(item, dict)]}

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
            if self.paused():
                raise Refused("paused")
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
            self._restart_after_change("migrated", check=False)
            return self._event("migrated")
        finally:
            self.lock.release()

    def undo(self) -> dict:
        """Put the older copy back; the Cloud login is shared and stays."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if self.paused():
                raise Refused("paused")
            if self.kind() != "migrated" or not (self.journal / "previous/cloud").is_dir():
                raise Refused("nothing_to_undo")
            self._undo_files()
            self._restart_after_change("undone")
            return self._event("undone_restarting")
        finally:
            self.lock.release()

    def _restart_after_change(self, done: str, check: bool = True) -> None:
        """Check and restart Core once files have already changed.

        A failure here must not read as "nothing was changed": the change
        stays, and the owner is told Home Assistant still needs a restart.
        """
        try:
            if check:
                self.supervisor.check_config()
            self.supervisor.restart_core()
        except Exception:  # noqa: BLE001 - reported as restart_needed
            self._event("restart_needed", after=done)
            raise Refused("restart_needed") from None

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
            try:
                connection = parse(data) if isinstance(data, bytes) else parse(json.dumps(data).encode())
            except ValueError as err:
                code = str(err)
                raise Refused(code if re.fullmatch(r"[a-z_]{1,40}", code) else "not_connection_file") from None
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
            self._restart_after_change("installed", check=False)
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
            if self.paused():
                raise Refused("paused")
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
            self._restart_after_change("removed")
            return self._event("removed_restarting")
        finally:
            self.lock.release()

    # ----- use the official Home Assistant Link for a while, and come back
    # Files that belong to Self-hosted Link while it runs, by name in paused/.
    # .storage/cloud is moved as a whole (never edited) so a Nabu Casa sign-in
    # on the official Link cannot reset the self-hosted preferences.
    SWITCHED = (("cloud", "custom_components/cloud"), ("dot-cloud", ".cloud"), ("storage-cloud", ".storage/cloud"))

    def paused(self) -> bool:
        """Switched to the official Link, or in the middle of switching."""
        return bool(self._switch_state())

    def _switch_state(self) -> dict:
        try:
            value = json.loads(read(self.journal / "paused/state.json", 16384))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, Refused):
            return {}

    def _set_switch(self, **values) -> None:
        state = self._switch_state()
        state.update(values)
        write(self.journal / "paused/state.json", json.dumps(state).encode())

    def _aside(self, live: Path, label: str) -> None:
        """Move a live file or folder into a new kept folder; never delete."""
        self.journal.mkdir(mode=0o700, exist_ok=True)
        keep = Path(tempfile.mkdtemp(prefix=f"{label}-{int(time.time())}-", dir=self.journal))
        os.rename(live, keep / live.name)

    def _undo_pause_files(self) -> None:
        """Put every moved item back (idempotent). Live copies that appeared meanwhile are kept aside."""
        paused, path = self.journal / "paused", self.config / "configuration.yaml"
        for name, live in self.SWITCHED:
            if (paused / name).exists() or (paused / name).is_symlink():
                target = self.config / live
                if target.exists() or target.is_symlink():
                    self._aside(target, "conflict")
                os.rename(paused / name, target)
        state = self._switch_state()
        try:
            if sha256(read(path)) == state.get("official_sha256"):
                write(path, read(paused / "configuration.yaml"), like=path)
        except FileNotFoundError:
            pass

    def _resumed_configuration(self, state: dict) -> bytes | None:
        """configuration.yaml for the way back, or None to keep it; refuses before anything moves."""
        paused, path = self.journal / "paused", self.config / "configuration.yaml"
        current = read(path)
        if sha256(current) == state.get("official_sha256"):
            return read(paused / "configuration.yaml")
        if sha256(current) == state.get("original_sha256"):
            return None
        # Edited while on the official Link: keep the edits, add the cloud: block back.
        try:
            text = current.decode("utf-8")
        except UnicodeError:
            raise Refused("configuration_unreadable") from None
        if "cloud" in _top_keys(text):
            return None
        new = text.rstrip() + "\n\n" + read(paused / "cloud-block.yaml").decode("utf-8")
        _top_keys(new)
        return new.encode("utf-8")

    def _finish_resume_files(self) -> None:
        """Self-hosted files back in place (idempotent); what the official Link wrote is kept aside."""
        paused, path = self.journal / "paused", self.config / "configuration.yaml"
        new = self._resumed_configuration(self._switch_state())
        for name, live in self.SWITCHED:
            if (paused / name).exists() or (paused / name).is_symlink():
                target = self.config / live
                if target.exists() or target.is_symlink():
                    self._aside(target, "official")
                os.rename(paused / name, target)
        if new is not None:
            write(path, new, like=path)
        os.rename(paused, self.journal / f"resumed-{int(time.time())}")

    def _mark_core_stopped(self) -> None:
        """Remember that this app stops Core, so a start that fails afterwards is retried."""
        state = self._load()
        state["core_stopped_by_app"] = now()
        self._save(state)

    @staticmethod
    def _due(state: dict, key: str, seconds: int = 3600) -> bool:
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(state.get(key, ""))).total_seconds()
        except (TypeError, ValueError):
            age = seconds
        return age >= seconds

    def _start_core_again(self, state: dict) -> None:
        """Start Core after a switch left it stopped, at most once an hour."""
        if self._due(state, "paused_start_try"):
            state["paused_start_try"] = now()
            self._save(state)
            self._safe(self.supervisor.start_core)

    def recover_switch(self) -> str | None:
        """Finish or undo a switch an app restart interrupted; Core is stopped first and started again."""
        phase = self._switch_state().get("phase")
        if phase not in ("pausing", "resuming"):
            return None
        # Checks that need no stop come first, so a switch stuck on them never stops Core.
        if phase == "pausing":
            known = {"state.json", "configuration.yaml", "cloud-block.yaml", *(name for name, _ in self.SWITCHED)}
            if any(item.name not in known for item in (self.journal / "paused").iterdir()):
                raise Refused("unknown_layout")
        else:
            self._resumed_configuration(self._switch_state())
        state = self._load()
        if not self._due(state, "switch_retry_at"):
            # The last attempt stopped Core and still failed: not again within the hour.
            raise Refused(str(state.get("switch_retry_reason") or "switch_stuck"))
        self._mark_core_stopped()
        try:
            # Files never move under a running (or starting) Core: the official
            # integration could save its own files over the ones put back.
            self.supervisor.stop_core()
            if phase == "pausing":
                self._undo_pause_files()
                for leftover in (self.journal / "paused").iterdir():
                    if leftover.name not in ("state.json", "configuration.yaml", "cloud-block.yaml"):
                        raise Refused("unknown_layout")
                os.rename(self.journal / "paused", self.journal / f"pause-undone-{int(time.time())}")
            else:
                self._finish_resume_files()
        except Exception as err:
            state = self._load()
            state["switch_retry_at"] = now()
            state["switch_retry_reason"] = getattr(err, "reason", type(err).__name__)
            self._save(state)
            raise
        finally:
            self._safe(self.supervisor.start_core)
        state = self._load()
        if "switch_retry_at" in state or "switch_retry_reason" in state:
            state.pop("switch_retry_at", None)
            state.pop("switch_retry_reason", None)
            self._save(state)
        return self._event("switch_recovered", phase=phase)["state"]

    def use_official(self) -> dict:
        """Owner pressed "Use the official Home Assistant Link".

        With Core stopped, the shim, .cloud (logins, remote certificates) and
        .storage/cloud move into .selfhost-cloud/paused/ and the cloud: block
        leaves configuration.yaml. Core then starts its built-in Link with Nabu
        Casa, signed out. Every step is recorded, so an interrupted switch is
        undone at the next start; Core is always started again.
        """
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if not self.installed():
                raise Refused("not_installed")
            if self._switch_state():
                raise Refused("paused")
            if self.supervisor.busy():
                raise Refused("busy_backup")
            path = self.config / "configuration.yaml"
            for _, live in self.SWITCHED:
                if (self.config / live).is_symlink():
                    raise Refused("unsafe_file")
            if not self.shim.is_dir():
                raise Refused("unsafe_file")
            original = read(path)
            try:
                rest, block = split_cloud(original.decode("utf-8"))
            except UnicodeError:
                raise Refused("configuration_unreadable") from None
            stripped = rest.encode("utf-8")
            paused = self.journal / "paused"
            if paused.exists():
                self._aside(paused, "paused-leftover")
            paused.mkdir(mode=0o700)
            write(paused / "configuration.yaml", original)
            write(paused / "cloud-block.yaml", block.encode("utf-8"))
            self._set_switch(phase="pausing", at=now(), app=self.app_version,
                             original_sha256=sha256(original), official_sha256=sha256(stripped))
            self._event("pausing")
            self._mark_core_stopped()
            failure = None
            try:
                self.supervisor.stop_core()
                if read(path) != original:
                    raise Refused("configuration_changed")
                for name, live in self.SWITCHED:
                    if (self.config / live).exists():
                        os.rename(self.config / live, paused / name)
                write(path, stripped, like=path)
                self.supervisor.check_config()
                self._set_switch(phase="paused")
            except Exception as err:  # noqa: BLE001 - put everything back, start Core
                failure = err
                try:
                    self._undo_pause_files()
                    os.rename(paused, self.journal / f"pause-failed-{int(time.time())}")
                except Exception:  # noqa: BLE001 - recover_switch finishes it at the next pass
                    pass
            finally:
                self._safe(self.supervisor.start_core)
            if failure is not None:
                self._event("pause_failed")
                if isinstance(failure, Refused):
                    raise failure
                raise Refused("check_failed")
            return self._event("paused")
        finally:
            self.lock.release()

    def back_to_selfhosted(self) -> dict:
        """Owner pressed "Back to Self-hosted Link": put the paused files back exactly.

        Also finishes a way back that stopped halfway (phase resuming).
        """
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            phase = self._switch_state().get("phase")
            if phase not in ("paused", "resuming"):
                raise Refused("not_paused")
            if self.supervisor.busy():
                raise Refused("busy_backup")
            if phase == "paused" and not (self.journal / "paused/cloud").is_dir():
                raise Refused("unknown_layout")
            # A configuration.yaml edited on the official Link must still take the
            # cloud: block back: refuse now, while nothing has moved and Core runs.
            self._resumed_configuration(self._switch_state())
            self._set_switch(phase="resuming", resumed_at=now())
            self._event("resuming")
            self._mark_core_stopped()
            checked = True
            try:
                try:
                    self.supervisor.stop_core()
                except Exception:  # noqa: BLE001 - nothing moved yet; the owner can try again
                    if phase == "paused":
                        self._set_switch(phase="paused")
                    raise Refused("stop_failed") from None
                self._finish_resume_files()
                state = self._load()
                if state.get("notified"):
                    # Take down a shown notice (such as switch_stuck) now: once
                    # "notified" is cleared, nothing else would dismiss it.
                    self._safe(self.supervisor.dismiss, NOTIFICATION_ID)
                state["notified"] = {}
                state.pop("switch_retry_at", None)
                state.pop("switch_retry_reason", None)
                self._save(state)
                try:
                    self.supervisor.check_config()
                except Exception:  # noqa: BLE001 - the files are the ones that ran before
                    checked = False
            finally:
                self._safe(self.supervisor.start_core)
            if not checked:
                self._event("resumed_check_failed")
                raise Refused("check_failed")
            return self._event("resumed_restarting")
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
        for name in (*OWN_MODULES, *OWN_ASSETS):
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
                    if field == "name":
                        # Display only: keep a synced name, else the bundle's.
                        if isinstance(live.get("name"), str) and live["name"]:
                            new["name"] = live["name"]
                    elif field in live:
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
            try:
                if self.recover_switch():
                    return {"state": "switch_recovered"}
            except Exception as err:  # noqa: BLE001 - reported; tried again on a later pass
                reason = getattr(err, "reason", type(err).__name__)
                self._notify(self._load(), "switch_stuck", reason)
                return self._event("switch_stuck", reason=reason)
            if self.paused():
                # The owner chose the official Link: nothing to watch or repair,
                # but Core must not stay stopped after a switch.
                state = self._load()
                if not self.supervisor.core_running():
                    self._start_core_again(state)
                elif state.pop("core_stopped_by_app", None):
                    self._save(state)
                return self._event("paused")
            if not self.supervisor.core_running():
                state = self._load()
                state.setdefault("core_down_since", now())
                self._save(state)
                if state.get("core_stopped_by_app"):
                    # This app stopped Core for a switch and starting it again failed.
                    self._start_core_again(state)
                return self._event("core_not_running", since=state["core_down_since"])
            version = self.supervisor.core_version()
            state = self._load()
            down, stopped = state.pop("core_down_since", None), state.pop("core_stopped_by_app", None)
            if down or stopped:
                self._save(state)
            self._confirm_rollback(state, version)
            pending = state.get("rollback")
            if isinstance(pending, dict) and pending.get("from") == version \
                    and not pending.get("done") and not pending.get("gave_up"):
                try:
                    started = datetime.fromisoformat(str(pending.get("at")))
                    age = (datetime.now(UTC) - started).total_seconds()
                except ValueError:
                    age = ROLLBACK_SECONDS
                if age < ROLLBACK_SECONDS:
                    # Supervisor is backing up and installing; nothing to add meanwhile.
                    return self._event("rollback_running", to=pending.get("to"))
                pending["gave_up"] = now()
                (state.get("rollback_done") or {}).pop(f"{version}:{self.build}", None)
                self._save(state)
            changed = self.ensure_files()
            status = self.shim_status()
            if changed:
                return self._restart_once(state, version, "files", changed)
            if status and status.get("core") == version and status.get("shim") != self.shim_version:
                # An older shim is still loaded (an app update whose restart was
                # deferred or refused). Retry; _restart_once keeps the once-per-build limit.
                return self._restart_once(state, version, "upgrade", [status.get("shim")])
            if not status or status.get("core") != version or status.get("shim") != self.shim_version:
                # The shim has not run on this Core yet; give it a few more passes
                # (a Core start after an update can take a while).
                seen = state.setdefault("waiting", {})
                key = f"{version}:{self.build}"
                seen[key] = seen.get(key, 0) + 1
                self._save(state)
                if seen[key] >= SHIM_WAIT_PASSES:
                    cause = self._cause(state, version)
                    self._bad(state, version, "shim_not_loaded")
                    self._notify(state, "shim_not_loaded", cause)
                    return self._event("shim_not_loaded", reason=cause)
                return self._event("waiting_for_shim")
            if status.get("state") == "failed_closed":
                reason = str(status.get("reason", ""))
                kind = ("needs_config" if reason in NEEDS_CONFIG else
                        "needs_repair" if reason in NEEDS_REPAIR else "needs_update")
                detail = str(status.get("detail") or "")[:80]
                code = f"{reason}:{detail}" if detail else reason
                if kind == "needs_update":
                    self._bad(state, version, kind)
                self._notify(state, kind, code)
                return self._event(kind, reason=code)
            last = state.get("last_restart", "")
            if status.get("restart_needed") and status.get("updated", "") > last:
                return self._restart_once(state, version, "shim_request", status["restart_needed"])
            if status.get("state") == "running":
                return self._running(state, version, status)
            if status.get("state") == "builtin_setup_failed":
                # Home Assistant's own Cloud did not start on this Core: an app
                # update is needed; restarting or Repair cannot fix it.
                reason = f"builtin_setup_failed:{status.get('reason', '')}"
                cause = self._cause(state, version)
                if cause != "unknown":
                    reason += f":{cause}"
                self._bad(state, version, "needs_update")
                self._notify(state, "needs_update", reason)
                return self._event("needs_update", reason=reason)
            state["odd"] = state.get("odd", 0) + 1
            self._save(state)
            if state["odd"] >= 3:
                self._notify(state, "needs_update", f"unknown_shim_state:{status.get('state')}")
            return self._event("unknown_shim_state", shim=status.get("state"))
        finally:
            self.lock.release()

    def _running(self, state: dict, version: str, status: dict) -> dict:
        """Cloud started; check the connection, then anything worth a quiet notice."""
        changed = False
        if state.get("bad") or state.get("odd"):
            # Cloud runs on this Core: nothing to go back from.
            state.pop("bad", None)
            state["odd"] = 0
            changed = True
        if self._offline(status):
            state["offline"] = state.get("offline", 0) + 1
            self._save(state)
            if state["offline"] >= 3:
                self._notify(state, "cloud_disconnected")
            return self._event("cloud_disconnected", passes=state["offline"])
        if state.get("offline"):
            state["offline"] = 0
            changed = True
        if changed:
            self._save(state)
        self._record_good(state, version, status)
        notes = self._notes(state, status)
        if notes:
            kind, reason = notes[0]
            self._notify(state, kind, reason)
            if kind == "server_update_needed":
                # Only a server update fixes this, so nothing restarts here.
                return self._event(kind, reason=reason)
            return self._event("ok", notes=[f"{k}:{r}" if r else k for k, r in notes])
        if state.get("notified"):
            state["notified"] = {}
            self._save(state)
            self._safe(self.supervisor.dismiss, NOTIFICATION_ID)
        return self._event("ok")

    def _notes(self, state: dict, status: dict) -> list[tuple[str, str]]:
        """Non-urgent notices while Cloud runs, most important first."""
        notes = []
        login = state.get("login") or {}
        value, beat = status.get("logged_in"), status.get("heartbeat")
        if isinstance(beat, str):
            if value is True:
                state["login"] = {"value": True, "beat": beat}
            elif value is False and login.get("value") is True and beat > str(login.get("beat", "")):
                # Signed in before, explicitly signed out now (a newer heartbeat).
                state["login"] = {"value": False, "beat": beat, "notice": True}
            if state.get("login") != login:
                self._save(state)
        if (state.get("login") or {}).get("notice") and value is not False and (
                value is True or status.get("iot_connected") is True):
            # Signed in again (or connected, which needs a login) while the
            # monitor could not say so with a heartbeat: the notice is over.
            state["login"] = {"value": True, "beat": str(beat or "")}
            self._save(state)
        if (state.get("login") or {}).get("notice"):
            # Kept across restarts (a fresh status has no heartbeat yet).
            notes.append(("logged_out", ""))
        foreign = status.get("server_foreign")
        if isinstance(foreign, list) and foreign:
            # The server sends Home Assistant (and its Cloud login) to another host.
            notes.insert(0, ("server_foreign", ",".join(str(n) for n in foreign)[:200]))
        missing = status.get("server_missing")
        if isinstance(missing, list) and missing:
            notes.append(("server_update_needed", ",".join(str(n) for n in missing)[:200]))
        warnings = [str(item) for item in status.get("warnings") or [] if isinstance(item, str)]
        limited = sorted({item for item in warnings if item.split(":", 1)[0] in NOTICE_WARNINGS})
        if status.get("monitor") in ("unavailable", "degraded"):
            limited.append(f"monitor_{status['monitor']}")
        if limited:
            notes.append(("degraded", ",".join(limited)[:200]))
        voice = str(status.get("voice") or "off")
        if voice == "unavailable:settings_invalid":
            notes.append(("voice_settings", ""))
        elif voice.startswith("unavailable:"):
            notes.append(("voice_off", voice.split(":", 1)[1][:80]))
        placeholders = status.get("server_placeholders")
        if isinstance(placeholders, list) and placeholders:
            notes.append(("new_feature_unsupported", ",".join(str(n) for n in placeholders)[:200]))
        return notes

    # ----- last version that worked, and going back to it
    def _record_good(self, state: dict, version: str, status: dict) -> None:
        if status.get("logged_in") is not True or status.get("iot_connected") is not True:
            return
        if status.get("core") != version or status.get("shim") != self.shim_version:
            return
        if core_version_tuple(version) is None or version in BLOCKED:
            return
        good = [item for item in state.get("last_good", []) if isinstance(item, dict)]
        if good and good[-1].get("core") == version:
            return
        good = [item for item in good if item.get("core") != version]
        good.append({"core": version, "hass_nabucasa": status.get("hass_nabucasa"),
                     "shim": self.shim_version, "build": self.build, "at": now()})
        state["last_good"] = good[-3:]
        self._save(state)

    def _bad(self, state: dict, version: str, kind: str) -> None:
        """Cloud is off on this Core until an app update; remember it for the rollback offer."""
        if state.get("bad") != {"core": version, "kind": kind}:
            state["bad"] = {"core": version, "kind": kind}
            self._save(state)

    def rollback_target(self, state: dict | None = None, version: str | None = None) -> str | None:
        """The newest earlier Core on which Cloud worked here, while Cloud is off on this one."""
        state = state if state is not None else self._load()
        bad = state.get("bad") or {}
        try:
            version = version or self.supervisor.core_version()
        except Exception:  # noqa: BLE001
            return None
        current = core_version_tuple(version)
        if current is None or bad.get("core") != version:
            return None
        status = self.shim_status() or {}
        if status.get("state") == "running" and status.get("core") == version:
            return None  # Cloud works on this Core after all
        if f"{version}:{self.build}" in (state.get("rollback_done") or {}):
            return None
        options = [item.get("core") for item in state.get("last_good", []) if isinstance(item, dict)]
        options = [core for core in options if core not in BLOCKED and core_version_tuple(core)
                   and core_version_tuple(core) < current]
        return max(options, key=core_version_tuple) if options else None

    def rollback(self) -> dict:
        """Owner pressed "Go back": install the last Core on which Cloud worked (manual only)."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if not self.installed():
                raise Refused("not_installed")
            if self.paused():
                raise Refused("paused")
            state = self._load()
            version = self.supervisor.core_version()
            target = self.rollback_target(state, version)
            if target is None:
                raise Refused("no_rollback")
            if target in BLOCKED or core_version_tuple(target) is None:
                raise Refused("no_rollback")
            if self.supervisor.busy():
                raise Refused("busy_backup")
            # Recorded first, so a crash or timeout can never start a second one.
            state.setdefault("rollback_done", {})[f"{version}:{self.build}"] = now()
            state["rollback"] = {"from": version, "to": target, "app": self.app_version, "at": now()}
            for table in ("restarts", "waiting"):
                state.setdefault(table, {}).pop(f"{target}:{self.build}", None)
            if state.get("notified"):
                self._safe(self.supervisor.dismiss, NOTIFICATION_ID)
            state["notified"], state["odd"] = {}, 0
            self._save(state)
            threading.Thread(target=self._core_update, args=(target,), name="selfhost_rollback",
                             daemon=True).start()
            return self._event("rollback_started", to=target)
        finally:
            self.lock.release()

    def _core_update(self, version: str) -> None:
        try:
            self.supervisor.core_update(version)
        except Exception as err:  # noqa: BLE001 - confirmed (or not) by the next passes
            cause = err.__cause__ or err
            if isinstance(cause, TimeoutError) or "timed out" in str(cause):
                # Supervisor keeps working on it; the next passes confirm it.
                self._event("rollback_running", to=version, note="timeout")
                return
            # Refused or failed: stop waiting, and let the owner try again.
            with self.lock:
                state = self._load()
                record = state.get("rollback")
                if isinstance(record, dict) and record.get("to") == version and not record.get("done"):
                    record["gave_up"] = now()
                    (state.get("rollback_done") or {}).pop(f"{record.get('from')}:{self.build}", None)
                    self._save(state)
            self._event("rollback_failed", to=version, note=type(err).__name__)

    def _confirm_rollback(self, state: dict, version: str) -> None:
        record = state.get("rollback")
        if isinstance(record, dict) and record.get("to") == version and not record.get("done"):
            record["done"] = now()
            # The gate keeps holding the version that failed until a newer app.
            state.setdefault("failed_versions", {})[record["from"]] = record.get("app", self.app_version)
            self._save(state)

    def failed_versions(self) -> dict:
        try:
            failed = self._load().get("failed_versions") or {}
            return failed if isinstance(failed, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _cause(self, state: dict, version: str) -> str:
        """Why Core did not load the shim, as a fixed code; read once per Core and build."""
        causes = state.setdefault("causes", {})
        key = f"{version}:{self.build}"
        if key in causes:
            return causes[key]
        cause = "unknown"
        try:
            config = self.supervisor.core_config() or {}
            if config.get("recovery_mode") or config.get("safe_mode"):
                cause = "recovery_mode"
            else:
                log = self.supervisor.core_log()
                for pattern, code in (("Invalid config for 'cloud'", "invalid_cloud_config"),
                                      ("Invalid config for [cloud]", "invalid_cloud_config"),
                                      ("Unable to import component cloud", "import_failed"),
                                      ("Error loading custom_components.cloud", "import_failed"),
                                      ("Setup failed for custom integration 'cloud'", "setup_failed")):
                    if pattern in log:
                        cause = code
                        break
        except Exception:  # noqa: BLE001 - unknown is fine
            cause = "unknown"
        causes.clear()
        causes[key] = cause
        self._save(state)
        return cause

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

    def fast_app_update(self, event: dict) -> str | None:
        """After a pass that left Cloud down for want of a newer app, install one now.

        Only then: while Cloud works, a new release waits for Supervisor's
        normal auto-update, so a faulty release cannot break a working home at
        once. Each offered version is tried once. Returns the version asked for.
        """
        if not isinstance(event, dict) or event.get("state") not in FAST_UPDATE_EVENTS:
            return None
        if not self.lock.acquire(blocking=False):
            return None
        try:
            # repair_limit can also come while Cloud still runs (an older shim, or a
            # restart the shim asked for): then the normal, day-old update applies.
            status = self.shim_status() or {}
            if status.get("state") == "running" and status.get("core") == self.supervisor.core_version():
                return None
            info = self.supervisor.app_info()
            latest = info.get("version_latest") if isinstance(info, dict) else None
            if info.get("update_available") is not True or not isinstance(latest, str) \
                    or latest == self.app_version:
                return None
            state = self._load()
            tried = state.get("fast_update") if isinstance(state.get("fast_update"), dict) else {}
            if latest in tried or self.supervisor.busy():
                return None
            entity = self._app_update_entity(latest)
            if entity is None:
                return None
            state["fast_update"] = {latest: now()}
            self._save(state)
            try:
                # Through Home Assistant: Supervisor does not let an app update itself.
                # Kept under the lock so Repair or Go back cannot start meanwhile.
                self.supervisor.call_service("update", "install", {"entity_id": entity})
            except Exception as err:  # noqa: BLE001
                if re.search(r"\(\d{3}\)$", str(err)):
                    # Refused (for example the owner skipped this version): nothing
                    # started; look again next pass rather than never.
                    state["fast_update"] = {}
                    self._save(state)
                    return None
                # The update stops this app, so a cut connection is expected.
            return latest
        except Exception:  # noqa: BLE001 - Supervisor's own auto-update still applies
            return None
        finally:
            self.lock.release()

    def _app_update_entity(self, latest: str) -> str | None:
        """This app's update entity, found by its versions rather than only its name."""
        def matches(item) -> bool:
            attributes = item.get("attributes") if isinstance(item, dict) else None
            return isinstance(attributes, dict) and attributes.get("installed_version") == self.app_version \
                and attributes.get("latest_version") == latest
        usual = self.supervisor.core_state(APP_UPDATE_ENTITY)
        if matches(usual):
            return APP_UPDATE_ENTITY
        found = [item.get("entity_id") for item in self.supervisor.core_states()
                 if isinstance(item, dict) and str(item.get("entity_id", "")).startswith("update.")
                 and matches(item)
                 and any(name in str((item.get("attributes") or {}).get("title", "")).lower()
                         for name in ("self-hosted link", "self-hosted cloud"))]
        return found[0] if len(found) == 1 else None

    def repair(self) -> dict:
        """User pressed Repair: put files back and restart once more."""
        if not self.lock.acquire(blocking=False):
            raise Refused("busy")
        try:
            if not self.installed():
                raise Refused("not_installed")
            if self.paused():
                raise Refused("paused")
            changed = self.ensure_files()
            state = self._load()
            if state.get("notified"):
                self._safe(self.supervisor.dismiss, NOTIFICATION_ID)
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
        # One notification slot: remember only what it shows now, so any
        # change (including back to an earlier message) is sent again.
        if state.get("notified") == {kind: reason}:
            return
        state["notified"] = {kind: reason}
        self._save(state)
        text = list(MESSAGES.get(kind, MESSAGES["needs_repair"]))
        extra = []
        if kind in UPDATE_KINDS:
            try:
                if self.supervisor.app_info().get("update_available") is True:
                    extra.append(APP_UPDATE)
            except Exception:  # noqa: BLE001 - the plain text still helps
                pass
        if kind in ("needs_update", "shim_not_loaded", "repair_limit"):
            target = self.rollback_target(state)
            if target:
                extra.append(tuple(part.format(version=target) for part in ROLLBACK))
        for addition in extra:
            text = [f"{base} {more}" for base, more in zip(text, addition)]
        self._safe(self.supervisor.notify, "Self-hosted Link",
                   "\n\n".join(text) + f"\n\n(code: {kind}{':' + reason if reason else ''})", NOTIFICATION_ID)

    @staticmethod
    def _safe(call, *args) -> None:
        try:
            call(*args)
        except Exception:  # noqa: BLE001 - notifications are best effort
            pass
