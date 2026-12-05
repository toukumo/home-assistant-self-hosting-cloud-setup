#!/usr/bin/env python3
"""Self-hosted Link app: ingress page plus a background watch loop."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time

from admin import AdminCheck
from connection import probe_voice
from manager import Manager, Refused
from supervisor import Supervisor

try:
    # Optional: a fault in the update check must never stop the watch that
    # keeps Cloud working (a crashed app stays stopped even after an update).
    from update_gate import Gate
except Exception:  # noqa: BLE001
    logging.getLogger("selfhost_cloud").exception("Update check unavailable")
    Gate = None

INGRESS_PEER = "172.30.32.2"
MAX_BODY = 65536
INTERVAL = int(os.environ.get("SELFHOST_WATCH_SECONDS", "300"))
LOG = logging.getLogger("selfhost_cloud")

PAGE = """<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Self-hosted Link</title><style>
:root{color-scheme:light dark;--accent:light-dark(#006594,#7fd3ff);--line:light-dark(#c8c8c8,#555)}
body{font:16px/1.5 system-ui;max-width:40rem;margin:0 auto;padding:16px;overflow-wrap:anywhere}
section{margin-block:20px;padding-block-start:12px;border-block-start:1px solid var(--line)}
button{min-height:44px;margin:4px 4px 4px 0;padding:8px 14px;font:inherit;border:1px solid var(--line);border-radius:8px}
button.main{background:var(--accent);color:light-dark(#fff,#12212a);border-color:var(--accent)}
input{display:block;margin-block:8px;font:inherit;max-width:100%;width:22rem}label{display:block;margin-block-start:8px}dt{font-weight:600}dd{margin:0 0 8px}
[hidden]{display:none}</style>
<main><h1>Self-hosted Link</h1><p id="summary" role="status"></p>
<section id="install" hidden><h2 data-t="installTitle"></h2><p data-t="installHelp"></p>
<input id="file" type="file" accept=".json,application/json"><button class="main" id="do-install" data-t="install"></button></section>
<section id="migrate" hidden><h2 data-t="migrateTitle"></h2><p data-t="migrateHelp"></p>
<button class="main" id="do-migrate" data-t="migrate"></button></section>
<section id="manage" hidden><dl id="facts"></dl><button class="main" id="do-repair" data-t="repair"></button>
<button id="do-remove" data-t="remove"></button><button id="do-undo" data-t="undo" hidden></button></section>
<section id="official" hidden><h2 id="of-title"></h2><p id="of-help"></p><button id="do-official"></button></section>
<section id="rollback" hidden><h2 id="rb-title"></h2><p id="rb-help"></p><button class="main" id="do-rollback"></button></section>
<section id="voice" hidden><h2 data-t="voiceTitle"></h2><p data-t="voiceHelp"></p><p id="v-state" role="status"></p>
<label>STT <input id="v-stt" inputmode="url" placeholder="tcp://192.168.1.10:10300"></label><button class="vcheck" data-k="stt" data-t="check"></button>
<label>TTS <input id="v-tts" inputmode="url" placeholder="tcp://192.168.1.10:10200"></label><button class="vcheck" data-k="tts" data-t="check"></button>
<label>TTS (ja) <input id="v-tts_ja" inputmode="url" placeholder="tcp://192.168.1.10:10201"></label><button class="vcheck" data-k="tts_ja" data-t="check"></button>
<p id="v-probe" role="status"></p><button class="main" id="do-voice" data-t="saveVoice"></button></section>
<p id="result" role="status"></p></main>
<script>
const token=TOKEN;const lang=(navigator.language||'en').slice(0,2);
const ALL={en:{installTitle:'Connect to your Link server',installHelp:'Choose ha-connection.json from your server administrator. Home Assistant restarts once.',install:'Connect',repair:'Repair',remove:'Disconnect',working:'Working… Home Assistant may restart. Reopen this page in two minutes.',
ok:'Link is ready. Sign in under Settings → Home Assistant Link (called Home Assistant Cloud before 2026.12).',notInstalled:'Not connected yet.',checking:'Checking…',confirmRemove:'Disconnect and restore the original configuration? Home Assistant restarts.',
core:'Home Assistant',shim:'Link connection',server:'Server',lastCheck:'Last check',failed:'Stopped:',
migrateTitle:'Move the existing Link connection',migrateHelp:'An older self-hosted Link copy is installed. Move it to this app so it keeps working after updates. Your Link login stays; Home Assistant restarts once.',migrate:'Move to this app',undo:'Undo move',confirmUndo:'Put the older copy back? Home Assistant restarts.',
voiceTitle:'Voice services (optional)',voiceHelp:'Link speech can use your own Wyoming speech-to-text and text-to-speech services. Enter tcp://IP:port on your home network, or leave all empty to turn this off. Saving restarts Home Assistant once.',check:'Check',saveVoice:'Save voice services',
voiceOn:'Voice: on',voiceOff:'Voice: off',voiceUnavailable:'Voice: stopped —',voiceBadSettings:'the saved addresses are not valid; enter them again.',voiceNeedsUpdate:'Home Assistant changed; update this app.',noChange:'Nothing changed.',
probe:{ok:'Responds as expected.',wrong_service:'Something answers, but not the expected Wyoming service.',unreachable:'No answer from this address.',cannot_check_loopback:'127.0.0.1 means Home Assistant’s own host; this app cannot check it. Save and try a voice command.'},
reasons:{admin_required:'Only a Home Assistant administrator can do this.',bad_voice:'Use tcp:// followed by a private IP and port, with both STT and TTS.',bad_voice_uri:'Use tcp:// followed by a private IP and port.',bad_request:'The request was not understood. Reload this page.',failed:'Something went wrong. Reload this page to see the current state, then try again.',ingress_only:'This page is out of date. Reload it.',restart_failed:'Home Assistant could not be restarted, so nothing was saved.',busy_backup:'Home Assistant is busy (for example with a backup). Try again in a few minutes.',not_installed:'Connect first.',voice_pending:'This Home Assistant uses local voice through Link. Moving it will be possible in a later version.',unknown_layout:'The installed Link copy is not one this app knows; nothing was changed.',use_undo:'Use Undo move instead.',nothing_to_undo:'There is nothing to undo.',no_previous_copy:'No older copy found.',already_installed:'Already connected.',previous_setup_app:'An older setup app installed Link here. Moving it to this app is not available yet.',custom_cloud_exists:'Another custom Link integration is installed.',cloud_login_exists:'A Link login already exists; it is kept as is.',cloud_configured:'configuration.yaml already has a cloud: section.',configuration_unreadable:'configuration.yaml could not be read safely. Check it for a top-level key that appears twice, a << merge key or a second --- document, fix it and try again.',check_failed:'Home Assistant rejected the configuration; nothing was changed.',logged_in:'Sign out of Link first.',configuration_changed:'configuration.yaml changed since setup; edit it by hand or keep the connection.',not_connection_file:'This is not a connection file.',bad_server_address:'The server address in the file is not valid.',fragment_mismatch:'The file was edited; ask for a new one.',bad_keys:'The keys in the file are not valid.',busy:'Another action is running.',restart_needed:'The change was made, but Home Assistant’s configuration check failed or it could not be restarted. Check Settings → System → Repairs, then restart Home Assistant to finish.'}},
ko:{installTitle:'Link 서버에 연결',installHelp:'서버 관리자에게 받은 ha-connection.json을 선택하세요. Home Assistant가 한 번 재시작됩니다.',install:'연결',repair:'복구',remove:'연결 해제',working:'작업 중… Home Assistant가 재시작될 수 있습니다. 2분 뒤 이 화면을 다시 여세요.',
ok:'Link 준비 완료. 설정 → Home Assistant Link(2026.12 이전 이름 Home Assistant Cloud)에서 로그인하세요.',notInstalled:'아직 연결되지 않았습니다.',checking:'확인 중…',confirmRemove:'연결을 해제하고 원래 설정으로 되돌릴까요? Home Assistant가 재시작됩니다.',
core:'Home Assistant',shim:'Link 연결',server:'서버',lastCheck:'마지막 확인',failed:'중지됨:',
migrateTitle:'기존 Link 연결 옮기기',migrateHelp:'예전 방식의 자체 Link 사본이 설치돼 있습니다. 업데이트 뒤에도 계속 동작하도록 이 앱으로 옮기세요. Link 로그인은 그대로이고 Home Assistant가 한 번 재시작됩니다.',migrate:'이 앱으로 옮기기',undo:'옮기기 되돌리기',confirmUndo:'예전 사본으로 되돌릴까요? Home Assistant가 재시작됩니다.',
voiceTitle:'음성 서비스(선택)',voiceHelp:'Link 음성이 집의 Wyoming 음성 인식·음성 합성 서비스를 쓰게 할 수 있습니다. 집 네트워크의 tcp://IP:포트를 입력하거나, 모두 비우면 끕니다. 저장하면 Home Assistant가 한 번 재시작됩니다.',check:'확인',saveVoice:'음성 서비스 저장',
voiceOn:'음성: 켜짐',voiceOff:'음성: 꺼짐',voiceUnavailable:'음성: 멈춤 —',voiceBadSettings:'저장된 주소가 올바르지 않습니다. 다시 입력하세요.',voiceNeedsUpdate:'Home Assistant가 바뀌었습니다. 이 앱을 업데이트하세요.',noChange:'바뀐 것이 없습니다.',
probe:{ok:'정상 응답합니다.',wrong_service:'응답은 있지만 기대한 Wyoming 서비스가 아닙니다.',unreachable:'이 주소에서 응답이 없습니다.',cannot_check_loopback:'127.0.0.1은 Home Assistant 자신의 주소라 이 앱에서는 확인할 수 없습니다. 저장한 뒤 음성 명령으로 확인하세요.'},
reasons:{admin_required:'Home Assistant 관리자만 이 작업을 할 수 있습니다.',bad_voice:'tcp:// 뒤에 사설 IP와 포트를 쓰고, STT와 TTS를 모두 입력하세요.',bad_voice_uri:'tcp:// 뒤에 사설 IP와 포트를 쓰세요.',bad_request:'요청을 이해하지 못했습니다. 이 화면을 새로고침하세요.',failed:'문제가 생겼습니다. 이 화면을 새로고침해 현재 상태를 확인한 뒤 다시 시도하세요.',ingress_only:'화면이 오래됐습니다. 새로고침하세요.',restart_failed:'Home Assistant를 재시작하지 못해 저장하지 않았습니다.',busy_backup:'Home Assistant가 다른 작업(백업 등) 중입니다. 몇 분 뒤 다시 하세요.',not_installed:'먼저 연결하세요.',voice_pending:'이 Home Assistant는 Link를 통한 로컬 음성을 씁니다. 옮기기는 다음 버전에서 지원합니다.',unknown_layout:'설치된 Link 사본을 알아볼 수 없어 아무것도 바꾸지 않았습니다.',use_undo:'옮기기 되돌리기를 쓰세요.',nothing_to_undo:'되돌릴 것이 없습니다.',no_previous_copy:'예전 사본이 없습니다.',already_installed:'이미 연결돼 있습니다.',previous_setup_app:'이전 설치 앱으로 설치된 Link가 있습니다. 이 앱으로 옮기는 기능은 아직 없습니다.',custom_cloud_exists:'다른 사용자 정의 Link 통합이 설치돼 있습니다.',cloud_login_exists:'기존 Link 로그인이 있어 그대로 둡니다.',cloud_configured:'configuration.yaml에 이미 cloud: 설정이 있습니다.',configuration_unreadable:'configuration.yaml을 안전하게 읽을 수 없습니다. 최상위 키가 두 번 나오거나 << 병합 키나 두 번째 --- 문서가 있는지 확인해 고친 뒤 다시 시도하세요.',check_failed:'Home Assistant가 설정을 거부해 아무것도 바꾸지 않았습니다.',logged_in:'먼저 Link에서 로그아웃하세요.',configuration_changed:'설치 뒤 configuration.yaml이 바뀌었습니다.',not_connection_file:'연결 파일이 아닙니다.',bad_server_address:'파일의 서버 주소가 올바르지 않습니다.',fragment_mismatch:'파일이 수정됐습니다. 새 파일을 받으세요.',bad_keys:'파일의 키가 올바르지 않습니다.',busy:'다른 작업이 진행 중입니다.',restart_needed:'변경은 적용됐지만 Home Assistant 설정 검사가 실패했거나 재시작하지 못했습니다. 설정 → 시스템 → 수리 항목을 확인한 뒤 Home Assistant를 재시작해 마무리하세요.'}},
ja:{installTitle:'Link サーバーに接続',installHelp:'サーバー管理者から受け取った ha-connection.json を選択してください。Home Assistant が一度再起動します。',install:'接続',repair:'修復',remove:'接続解除',working:'処理中… Home Assistant が再起動する場合があります。2 分後にこの画面を開き直してください。',
ok:'Link の準備ができました。設定 → Home Assistant Link(2026.12 より前は Home Assistant Cloud)でログインしてください。',notInstalled:'まだ接続されていません。',checking:'確認中…',confirmRemove:'接続を解除して元の設定に戻しますか？Home Assistant が再起動します。',
core:'Home Assistant',shim:'Link 接続',server:'サーバー',lastCheck:'最終確認',failed:'停止中:',
migrateTitle:'既存の Link 接続を移行',migrateHelp:'以前の方式の自前 Link コピーが入っています。更新後も動作するようこのアプリへ移行してください。Link のログインはそのままで、Home Assistant が一度再起動します。',migrate:'このアプリへ移行',undo:'移行を元に戻す',confirmUndo:'以前のコピーに戻しますか？Home Assistant が再起動します。',
voiceTitle:'音声サービス(任意)',voiceHelp:'Link 音声で自宅の Wyoming 音声認識・音声合成サービスを使えます。自宅ネットワークの tcp://IP:ポート を入力するか、すべて空にするとオフになります。保存すると Home Assistant が一度再起動します。',check:'確認',saveVoice:'音声サービスを保存',
voiceOn:'音声: オン',voiceOff:'音声: オフ',voiceUnavailable:'音声: 停止中 —',voiceBadSettings:'保存されたアドレスが正しくありません。入力し直してください。',voiceNeedsUpdate:'Home Assistant が変わりました。このアプリを更新してください。',noChange:'変更はありません。',
probe:{ok:'正常に応答しています。',wrong_service:'応答はありますが、想定した Wyoming サービスではありません。',unreachable:'このアドレスから応答がありません。',cannot_check_loopback:'127.0.0.1 は Home Assistant 自身のアドレスのため、このアプリからは確認できません。保存してから音声コマンドで確認してください。'},
reasons:{admin_required:'この操作は Home Assistant の管理者のみ実行できます。',bad_voice:'tcp:// の後にプライベート IP とポートを書き、STT と TTS の両方を入力してください。',bad_voice_uri:'tcp:// の後にプライベート IP とポートを書いてください。',bad_request:'リクエストを理解できませんでした。この画面を再読み込みしてください。',failed:'問題が発生しました。この画面を再読み込みして現在の状態を確認してから、もう一度お試しください。',ingress_only:'画面が古くなっています。再読み込みしてください。',restart_failed:'Home Assistant を再起動できなかったため保存していません。',busy_backup:'Home Assistant が別の処理(バックアップなど)中です。数分後にもう一度お試しください。',not_installed:'先に接続してください。',voice_pending:'この Home Assistant は Link 経由のローカル音声を使っています。移行は今後のバージョンで対応します。',unknown_layout:'入っている Link コピーを認識できないため何も変更していません。',use_undo:'「移行を元に戻す」を使ってください。',nothing_to_undo:'元に戻すものがありません。',no_previous_copy:'以前のコピーはありません。',already_installed:'すでに接続済みです。',previous_setup_app:'以前のセットアップアプリで入れた Link があります。このアプリへの移行はまだできません。',custom_cloud_exists:'別のカスタム Link 統合が入っています。',cloud_login_exists:'既存の Link ログインがあるため、そのままにします。',cloud_configured:'configuration.yaml に cloud: 設定があります。',configuration_unreadable:'configuration.yaml を安全に読めません。最上位のキーの重複、<< マージキー、2 つ目の --- ドキュメントがないか確認して直してから、もう一度お試しください。',check_failed:'設定が拒否されたため何も変更していません。',logged_in:'先に Link からログアウトしてください。',configuration_changed:'設定後に configuration.yaml が変更されています。',not_connection_file:'接続ファイルではありません。',bad_server_address:'ファイルのサーバーアドレスが正しくありません。',fragment_mismatch:'ファイルが編集されています。新しいファイルを受け取ってください。',bad_keys:'ファイルの鍵が正しくありません。',busy:'別の処理が実行中です。',restart_needed:'変更は適用されましたが、Home Assistant の設定チェックが失敗したか再起動できませんでした。設定 → システム → 修理 を確認してから Home Assistant を再起動して完了してください。'}}};const L=ALL[lang]||ALL.en;
const MORE={en:{signedIn:'Link is connected and signed in.',signIn:'Link is ready. Sign in under Settings → Home Assistant Link (called Home Assistant Cloud before 2026.12).',offline:'Signed in, but Home Assistant cannot reach your Link server right now. It retries by itself.',
 starting:'Waiting for Home Assistant to start Link…',remote:'Remote access',on:'On',off:'Off',app:'App',details:'Details',coreUpdate:'Home Assistant update',upd:{no_update:'None offered',compatible:'{v}: checked, safe for Link',held:'{v}: would stop Link, do not install',unchecked:'{v}: not checked yet, do not install for now',other:'{v}: do not install for now',stopped:'The update check is not running; do not install Home Assistant updates for now'},
 states:{running:'Running',failed_closed:'Stopped to keep your login safe',builtin_setup_failed:'Home Assistant’s own Link did not start'},
 events:{ok:'All good',waiting_for_shim:'Waiting for Home Assistant to restart',shim_not_loaded:'Home Assistant did not load Link; Link is off until a newer app supports this version',rollback_started:'Going back to the earlier Home Assistant version…',rollback_running:'Going back to the earlier Home Assistant version…',rollback_failed:'Going back did not work; nothing changed. You can try again.',restarted:'Restarted Home Assistant to apply a fix',restart_deferred_busy:'Waiting for a backup or update to finish before restarting',repair_limit:'A restart did not fix it; press Repair to try once more',check_failed:'Home Assistant rejected its configuration; nothing was changed',needs_update:'Link paused: this Home Assistant version is not supported yet',needs_config:'configuration.yaml does not match the server',cloud_disconnected:'Cannot reach the Link server',server_update_needed:'The server needs an update; ask your server administrator',core_not_running:'Home Assistant is not running',unknown_shim_state:'Unknown state',restart_needed:'The change was made, but Home Assistant still needs a restart'},
 reasons:{cloud_login_exists:'This Home Assistant already has a Link login (for example from a Nabu Casa trial). It is kept as is; sign out under Settings → Home Assistant Link (called Home Assistant Cloud before 2026.12), then connect again.',cloud_configured:'configuration.yaml already has a cloud: section. Remove that section yourself only if you know it is unused, or ask your server administrator.',unknown_layout:'An older Link copy is installed that this app does not recognise. Nothing was changed; ask your server administrator.',custom_cloud_exists:'Another custom Link integration is installed. Nothing was changed; ask your server administrator.',configuration_changed:'configuration.yaml changed after setup, so the app will not undo it automatically. Keep the connection, or ask your server administrator.',no_rollback:'There is no earlier version to go back to.'},
 rollbackTitle:'Get Link back now',rollbackHelp:'Link stopped after a Home Assistant update and worked on an earlier version. You can go back to that version now, or wait for a newer app that supports this one. Home Assistant makes a backup first; changes made since the update may be undone.',rollback:'Go back to {v}',confirmRollback:'Go back to Home Assistant {v}? A backup is made first, then Home Assistant restarts. Changes since the update may be undone.'},
ko:{signedIn:'Link가 연결돼 있고 로그인돼 있습니다.',signIn:'Link 준비 완료. 설정 → Home Assistant Link(2026.12 이전 이름 Home Assistant Cloud)에서 로그인하세요.',offline:'로그인은 돼 있지만 지금 Link 서버에 연결되지 않습니다. 스스로 다시 연결을 시도합니다.',
 starting:'Home Assistant가 Link를 시작하기를 기다리는 중…',remote:'원격 접속',on:'켜짐',off:'꺼짐',app:'앱',details:'자세히',coreUpdate:'Home Assistant 업데이트',upd:{no_update:'없음',compatible:'{v}: 검사 완료, 설치해도 Link 문제 없음',held:'{v}: Link가 멈추는 버전, 설치하지 마세요',unchecked:'{v}: 아직 검사 못함, 지금은 설치하지 마세요',other:'{v}: 지금은 설치하지 마세요',stopped:'업데이트 검사가 멈춰 있습니다. 지금은 Home Assistant 업데이트를 설치하지 마세요'},
 states:{running:'동작 중',failed_closed:'로그인을 보호하려고 멈춤',builtin_setup_failed:'Home Assistant 기본 Link가 시작되지 않음'},
 events:{ok:'정상',waiting_for_shim:'Home Assistant 재시작을 기다리는 중',shim_not_loaded:'Home Assistant가 Link를 불러오지 않았습니다. 이 버전을 지원하는 새 앱이 나올 때까지 Link가 꺼져 있습니다',rollback_started:'이전 Home Assistant 버전으로 되돌리는 중…',rollback_running:'이전 Home Assistant 버전으로 되돌리는 중…',rollback_failed:'되돌리기가 되지 않아 아무것도 바뀌지 않았습니다. 다시 시도할 수 있습니다.',restarted:'문제를 고치려고 Home Assistant를 재시작함',restart_deferred_busy:'백업·업데이트가 끝나면 재시작합니다',repair_limit:'재시작으로 고쳐지지 않았습니다. 복구를 눌러 한 번 더 시도할 수 있습니다',check_failed:'Home Assistant가 설정을 거부해 아무것도 바꾸지 않음',needs_update:'Link 멈춤: 이 Home Assistant 버전은 아직 지원하지 않습니다',needs_config:'configuration.yaml이 서버와 맞지 않음',cloud_disconnected:'Link 서버에 연결되지 않음',server_update_needed:'서버 업데이트가 필요합니다. 서버 관리자에게 문의하세요',core_not_running:'Home Assistant가 실행 중이 아님',unknown_shim_state:'알 수 없는 상태',restart_needed:'변경은 적용됐지만 Home Assistant 재시작이 필요합니다'},
 reasons:{cloud_login_exists:'이 Home Assistant에 이미 Link 로그인이 있습니다(예: Nabu Casa 체험). 그대로 두었습니다. 설정 → Home Assistant Link(2026.12 이전 이름 Home Assistant Cloud)에서 로그아웃한 뒤 다시 연결하세요.',cloud_configured:'configuration.yaml에 이미 cloud: 설정이 있습니다. 쓰지 않는 것이 확실할 때만 직접 지우거나, 서버 관리자에게 문의하세요.',unknown_layout:'이 앱이 알아보지 못하는 예전 Link 사본이 있습니다. 아무것도 바꾸지 않았습니다. 서버 관리자에게 문의하세요.',custom_cloud_exists:'다른 사용자 정의 Link 통합이 설치돼 있습니다. 아무것도 바꾸지 않았습니다. 서버 관리자에게 문의하세요.',configuration_changed:'설치 뒤 configuration.yaml이 바뀌어 앱이 자동으로 되돌리지 않습니다. 연결을 유지하거나 서버 관리자에게 문의하세요.',no_rollback:'되돌릴 이전 버전이 없습니다.'},
 rollbackTitle:'지금 Link 되살리기',rollbackHelp:'Home Assistant 업데이트 뒤 Link가 멈췄고, 이전 버전에서는 동작했습니다. 지금 그 버전으로 되돌리거나, 이 버전을 지원하는 새 앱을 기다릴 수 있습니다. Home Assistant가 먼저 백업합니다. 업데이트 뒤 바꾼 내용은 되돌려질 수 있습니다.',rollback:'{v}(으)로 되돌리기',confirmRollback:'Home Assistant {v}(으)로 되돌릴까요? 먼저 백업한 뒤 Home Assistant가 재시작됩니다. 업데이트 뒤 바꾼 내용은 되돌려질 수 있습니다.'},
ja:{signedIn:'Link に接続され、ログインしています。',signIn:'Link の準備ができました。設定 → Home Assistant Link(2026.12 より前は Home Assistant Cloud)でログインしてください。',offline:'ログイン済みですが、今は Link サーバーに接続できません。自動で再接続を試みます。',
 starting:'Home Assistant が Link を起動するのを待っています…',remote:'リモートアクセス',on:'オン',off:'オフ',app:'アプリ',details:'詳細',coreUpdate:'Home Assistant の更新',upd:{no_update:'なし',compatible:'{v}: 確認済み、Link に問題なし',held:'{v}: Link が止まるバージョン、インストールしないでください',unchecked:'{v}: まだ確認できていません、今はインストールしないでください',other:'{v}: 今はインストールしないでください',stopped:'更新の確認が止まっています。今は Home Assistant の更新をインストールしないでください'},
 states:{running:'動作中',failed_closed:'ログインを守るため停止中',builtin_setup_failed:'Home Assistant 標準の Link が起動しませんでした'},
 events:{ok:'正常',waiting_for_shim:'Home Assistant の再起動を待っています',shim_not_loaded:'Home Assistant が Link を読み込みませんでした。対応する新しいアプリが出るまで Link はオフです',rollback_started:'以前の Home Assistant バージョンに戻しています…',rollback_running:'以前の Home Assistant バージョンに戻しています…',rollback_failed:'戻せなかったため何も変わっていません。もう一度試せます。',restarted:'修正のため Home Assistant を再起動しました',restart_deferred_busy:'バックアップ・更新の完了後に再起動します',repair_limit:'再起動では直りませんでした。「修復」でもう一度試せます',check_failed:'設定が拒否されたため何も変更していません',needs_update:'Link 停止中: この Home Assistant バージョンはまだ未対応です',needs_config:'configuration.yaml がサーバーと一致しません',cloud_disconnected:'Link サーバーに接続できません',server_update_needed:'サーバーの更新が必要です。サーバー管理者に連絡してください',core_not_running:'Home Assistant が動作していません',unknown_shim_state:'不明な状態',restart_needed:'変更は適用されましたが、Home Assistant の再起動が必要です'},
 reasons:{cloud_login_exists:'この Home Assistant には既に Link ログインがあります(Nabu Casa の試用など)。そのままにしています。設定 → Home Assistant Link(2026.12 より前は Home Assistant Cloud)でログアウトしてから接続し直してください。',cloud_configured:'configuration.yaml に既に cloud: 設定があります。使っていないと確実な場合だけご自身で削除するか、サーバー管理者に相談してください。',unknown_layout:'このアプリが認識できない以前の Link コピーがあります。何も変更していません。サーバー管理者に相談してください。',custom_cloud_exists:'別のカスタム Link 統合が入っています。何も変更していません。サーバー管理者に相談してください。',configuration_changed:'設定後に configuration.yaml が変更されたため、アプリは自動で戻しません。接続を維持するか、サーバー管理者に相談してください。',no_rollback:'戻せる以前のバージョンがありません。'},
 rollbackTitle:'今すぐ Link を戻す',rollbackHelp:'Home Assistant の更新後に Link が止まり、以前のバージョンでは動作していました。今そのバージョンに戻すか、対応する新しいアプリを待つことができます。Home Assistant が先にバックアップします。更新後の変更は元に戻る場合があります。',rollback:'{v} に戻す',confirmRollback:'Home Assistant {v} に戻しますか?先にバックアップしてから Home Assistant が再起動します。更新後の変更は元に戻る場合があります。'}};
const M=MORE[lang]||MORE.en;Object.assign(L.reasons,M.reasons);
const OFF={en:{title:'Official Home Assistant Link',help:'Switch this Home Assistant to the official Home Assistant Link by Nabu Casa, for example to look at it or to use a Nabu Casa subscription. Self-hosted Link stops until you come back: remote access, Google and voice through your server are off. Your Self-hosted Link login and settings are kept and come back unchanged. Home Assistant stops and starts once.',use:'Use the official Home Assistant Link',confirmUse:'Switch to the official Home Assistant Link now? Home Assistant stops and starts once.',
 paused:'Home Assistant is using the official Home Assistant Link. Self-hosted Link is paused; its login and settings are kept.',back:'Back to Self-hosted Link',backHelp:'Puts Self-hosted Link back exactly as it was. Anything signed in on the official Link is kept aside. Home Assistant stops and starts once.',confirmBack:'Go back to Self-hosted Link now? Home Assistant stops and starts once.',
 reasons:{paused:'Self-hosted Link is paused. Press Back to Self-hosted Link first.',not_paused:'Self-hosted Link is not paused.',stop_failed:'Home Assistant could not be stopped, so nothing was changed. Try again in a few minutes.'},
 events:{switch_stuck:'Switching stopped halfway; the app tries again by itself about once an hour. Reason:',pausing:'Switching to the official Link…',paused:'Using the official Home Assistant Link',pause_failed:'Switching did not work; nothing changed',resuming:'Going back to Self-hosted Link…',resumed_restarting:'Back on Self-hosted Link',resumed_check_failed:'Back on Self-hosted Link, but Home Assistant reported a configuration problem; press Repair'}},
ko:{title:'공식 Home Assistant Link',help:'이 Home Assistant를 Nabu Casa의 공식 Home Assistant Link로 전환합니다(예: 공식 화면 확인, Nabu Casa 구독 사용). 돌아올 때까지 Self-hosted Link가 멈춰 서버를 통한 원격 접속·Google·음성을 쓸 수 없습니다. Self-hosted Link 로그인과 설정은 그대로 보관됐다가 돌아올 때 그대로 돌아옵니다. Home Assistant가 한 번 멈췄다 다시 시작합니다.',use:'공식 Home Assistant Link 사용',confirmUse:'지금 공식 Home Assistant Link로 전환할까요? Home Assistant가 한 번 멈췄다 다시 시작합니다.',
 paused:'Home Assistant가 공식 Home Assistant Link를 쓰고 있습니다. Self-hosted Link는 멈춰 있고 로그인과 설정은 보관돼 있습니다.',back:'Self-hosted Link로 돌아가기',backHelp:'Self-hosted Link를 전환 전과 똑같이 되돌립니다. 공식 Link에서 로그인한 정보는 따로 보관됩니다. Home Assistant가 한 번 멈췄다 다시 시작합니다.',confirmBack:'지금 Self-hosted Link로 돌아갈까요? Home Assistant가 한 번 멈췄다 다시 시작합니다.',
 reasons:{paused:'Self-hosted Link가 멈춰 있습니다. 먼저 Self-hosted Link로 돌아가기를 누르세요.',not_paused:'Self-hosted Link는 멈춰 있지 않습니다.',stop_failed:'Home Assistant를 멈추지 못해 아무것도 바꾸지 않았습니다. 몇 분 뒤 다시 시도하세요.'},
 events:{switch_stuck:'전환이 중간에 멈췄습니다. 앱이 약 한 시간마다 스스로 다시 시도합니다. 이유:',pausing:'공식 Link로 전환하는 중…',paused:'공식 Home Assistant Link 사용 중',pause_failed:'전환하지 못해 아무것도 바뀌지 않았습니다',resuming:'Self-hosted Link로 돌아가는 중…',resumed_restarting:'Self-hosted Link로 돌아옴',resumed_check_failed:'Self-hosted Link로 돌아왔지만 Home Assistant가 설정 문제를 알렸습니다. 복구를 누르세요'}},
ja:{title:'公式の Home Assistant Link',help:'この Home Assistant を Nabu Casa の公式 Home Assistant Link に切り替えます(公式の画面の確認、Nabu Casa のサブスクリプション利用など)。戻すまで Self-hosted Link は止まり、サーバー経由のリモートアクセス・Google・音声は使えません。Self-hosted Link のログインと設定は保管され、戻すとそのまま戻ります。Home Assistant が一度停止して再起動します。',use:'公式の Home Assistant Link を使う',confirmUse:'今すぐ公式の Home Assistant Link に切り替えますか？Home Assistant が一度停止して再起動します。',
 paused:'Home Assistant は公式の Home Assistant Link を使っています。Self-hosted Link は一時停止中で、ログインと設定は保管されています。',back:'Self-hosted Link に戻す',backHelp:'Self-hosted Link を切り替え前とまったく同じ状態に戻します。公式の Link でログインした情報は別に保管されます。Home Assistant が一度停止して再起動します。',confirmBack:'今すぐ Self-hosted Link に戻しますか？Home Assistant が一度停止して再起動します。',
 reasons:{paused:'Self-hosted Link は一時停止中です。先に「Self-hosted Link に戻す」を押してください。',not_paused:'Self-hosted Link は一時停止していません。',stop_failed:'Home Assistant を停止できなかったため何も変更していません。数分後にもう一度お試しください。'},
 events:{switch_stuck:'切り替えが途中で止まりました。アプリが約 1 時間ごとに自動で再試行します。理由:',pausing:'公式の Link に切り替えています…',paused:'公式の Home Assistant Link を使用中',pause_failed:'切り替えられなかったため何も変わっていません',resuming:'Self-hosted Link に戻しています…',resumed_restarting:'Self-hosted Link に戻りました',resumed_check_failed:'Self-hosted Link に戻りましたが、Home Assistant が設定の問題を報告しました。「修復」を押してください'}}};
const O=OFF[lang]||OFF.en;Object.assign(L.reasons,O.reasons);Object.assign(M.events,O.events);
document.documentElement.lang=['ko','ja'].includes(lang)?lang:'en';
for(const e of document.querySelectorAll('[data-t]'))e.textContent=L[e.dataset.t]||e.dataset.t;
const $=s=>document.querySelector(s),result=$('#result');
function reason(r){return (L.reasons||{})[r]||r}
async function post(path,body){result.textContent=L.working;for(const b of document.querySelectorAll('button'))b.disabled=true;
 try{const r=await fetch('./'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':token},body:JSON.stringify(body)});const d=await r.json();
  result.textContent=r.ok?(d.state==='voice_unchanged'?L.noChange:L.working):reason(d.reason||'');}catch(_){result.textContent=L.working}
 finally{for(const b of document.querySelectorAll('button'))b.disabled=false;setTimeout(load,4000)}}
function fact(k,v){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=v;$('#facts').append(dt,dd)}
async function load(){$('#summary').textContent=L.checking;try{const s=await (await fetch('./status')).json();
 const m=s.migration||{},canMove=!s.installed&&m.possible;
 $('#install').hidden=s.installed||canMove||(m.reason&&m.reason!=='no_previous_copy');$('#migrate').hidden=!canMove;
 $('#manage').hidden=!s.installed;$('#voice').hidden=!s.installed;$('#facts').textContent='';$('#official').hidden=!s.installed;
 $('#do-undo').hidden=s.kind!=='migrated';$('#do-remove').hidden=s.kind==='migrated';
 if(!s.installed){$('#summary').textContent=canMove||!m.reason||m.reason==='no_previous_copy'?L.notInstalled:reason(m.reason);return}
 const ob=$('#do-official');$('#of-title').textContent=O.title;
 if(s.paused){const pl=s.last||{};$('#summary').textContent=pl.state==='switch_stuck'?O.events.switch_stuck+' '+reason(pl.reason||''):O.paused;$('#manage').hidden=true;$('#voice').hidden=true;$('#rollback').hidden=true;
  $('#of-help').textContent=O.backHelp;ob.textContent=O.back;ob.className='main';ob.dataset.a='back';return}
 $('#of-help').textContent=O.help;ob.textContent=O.use;ob.className='';ob.dataset.a='use';
 const shim=s.shim||{},last=s.last||{},running=shim.state==='running';
 const offline=running&&shim.logged_in===true&&shim.iot_connected===false;
 $('#summary').textContent=!shim.state?M.starting:(!running?(M.states[shim.state]||shim.state):(offline?M.offline:(s.logged_in?M.signedIn:M.signIn)));
 fact(L.shim,M.states[shim.state]||shim.state||'-');
 if(running&&typeof shim.remote_connected==='boolean')fact(M.remote,shim.remote_connected?M.on:M.off);
 fact(L.lastCheck,last.at?(M.events[last.state]||last.state)+' · '+new Date(last.at).toLocaleString():'-');
 fact(L.server,s.server||'-');fact(L.core,shim.core||'-');
  const u=s.core_update;if(u&&u.state){let k={compatible:'compatible',no_update:'no_update',unchecked:'unchecked',held:'held',held_unknown_entity:'held',skipped_by_owner:'held',released_by_owner:'held'}[u.state]||'other';if(!(u.at>Date.now()/1000-3600))k='stopped';fact(M.coreUpdate,M.upd[k].replace('{v}',u.latest||''))}
 fact(M.details,[M.app+' '+(s.app||'-'),'shim '+(shim.shim||'-'),shim.reason||'',last.reason||last.why||''].filter(Boolean).join(' · '));
 $('#rollback').hidden=!s.rollback;$('#rb-title').textContent=M.rollbackTitle;$('#rb-help').textContent=M.rollbackHelp;
 $('#do-rollback').textContent=M.rollback.replace('{v}',s.rollback||'');$('#do-rollback').dataset.v=s.rollback||'';
 const v=s.voice||{};for(const k of ['stt','tts','tts_ja'])if(document.activeElement!==$('#v-'+k))$('#v-'+k).value=v[k]||'';
 const vs=shim.voice||'off';$('#v-state').textContent=vs==='on'?L.voiceOn:(vs==='off'?L.voiceOff:L.voiceUnavailable+' '+(vs==='unavailable:settings_invalid'?L.voiceBadSettings:L.voiceNeedsUpdate));
}catch(_){$('#summary').textContent=L.checking}}
for(const b of document.querySelectorAll('.vcheck'))b.onclick=async()=>{const k=b.dataset.k,out=$('#v-probe');out.textContent=L.checking;
 try{const r=await fetch('./voice/check',{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':token},body:JSON.stringify({uri:$('#v-'+k).value.trim(),kind:k==='stt'?'stt':'tts'})});const d=await r.json();
  out.textContent=b.previousElementSibling.textContent.trim()+': '+(r.ok?L.probe[d.state]||d.state:reason(d.reason==='bad_voice'?'bad_voice_uri':d.reason||''))}catch(_){out.textContent=reason('bad_voice_uri')}};
$('#do-voice').onclick=()=>post('voice',{stt:$('#v-stt').value.trim(),tts:$('#v-tts').value.trim(),tts_ja:$('#v-tts_ja').value.trim()});
$('#do-install').onclick=async()=>{const f=$('#file').files[0];if(!f||f.size>65536){result.textContent=reason('not_connection_file');return}
 try{await post('install',JSON.parse(await f.text()))}catch(_){result.textContent=reason('not_connection_file')}};
$('#do-repair').onclick=()=>post('repair',{});
$('#do-remove').onclick=()=>{if(confirm(L.confirmRemove))post('remove',{})};
$('#do-migrate').onclick=()=>post('migrate',{});
$('#do-rollback').onclick=()=>{const v=$('#do-rollback').dataset.v;if(v&&confirm(M.confirmRollback.replace('{v}',v)))post('rollback',{})};
$('#do-undo').onclick=()=>{if(confirm(L.confirmUndo))post('undo',{})};
async function waitBack(){for(let i=0;i<72;i++){await new Promise(r=>setTimeout(r,5000));try{const r=await fetch('./status');if(r.ok){load();return}}catch(_){}}load()}
$('#do-official').onclick=()=>{const back=$('#do-official').dataset.a==='back';if(confirm(back?O.confirmBack:O.confirmUse))post(back?'selfhosted':'official',{}).then(waitBack)};
load();
</script></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code: int, body, html: bool = False) -> None:
        data = body.encode() if html else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.client_address[0] != INGRESS_PEER:
            return self.reply(403, {"reason": "ingress_only"})
        if self.path == "/":
            return self.reply(200, PAGE.replace("TOKEN", json.dumps(self.server.token)), html=True)
        if self.path == "/status":
            return self.reply(200, self.server.manager.summary())
        return self.reply(404, {"reason": "not_found"})

    def do_POST(self):
        if (self.client_address[0] != INGRESS_PEER
                or self.path not in ("/install", "/repair", "/remove", "/migrate", "/undo", "/voice", "/voice/check",
                                     "/rollback", "/official", "/selfhosted")
                or self.headers.get_all("X-Setup-Token", []) != [self.server.token]):
            return self.reply(403, {"reason": "ingress_only"})
        if not self.server.admin(self.headers.get_all("X-Remote-User-Id", [])):
            return self.reply(403, {"reason": "admin_required"})
        try:
            if (len(self.headers.get_all("Content-Length", [])) != 1 or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type() != "application/json"):
                raise Refused("bad_request")
            try:
                length = int(self.headers["Content-Length"])
            except ValueError:
                raise Refused("bad_request") from None
            if not 0 < length <= MAX_BODY:
                raise Refused("not_connection_file")
            self.connection.settimeout(15)
            body = self.rfile.read(length)
            manager = self.server.manager
            if self.path == "/install":
                result = manager.install(body)
            elif self.path == "/repair":
                result = manager.repair()
            elif self.path == "/migrate":
                result = manager.migrate()
            elif self.path == "/undo":
                result = manager.undo()
            elif self.path == "/rollback":
                result = manager.rollback()
            elif self.path == "/official":
                result = manager.use_official()
            elif self.path == "/selfhosted":
                result = manager.back_to_selfhosted()
            elif self.path in ("/voice", "/voice/check"):
                try:
                    request = json.loads(body)
                except (UnicodeError, ValueError, RecursionError):
                    raise Refused("bad_voice") from None
                if not isinstance(request, dict):
                    raise Refused("bad_voice")
                if self.path == "/voice":
                    result = manager.set_voice({k: v for k, v in request.items() if v} or None)
                else:
                    if request.get("kind") not in ("stt", "tts"):
                        raise Refused("bad_voice")
                    try:
                        result = {"state": probe_voice(request.get("uri"), request["kind"])}
                    except ValueError:
                        raise Refused("bad_voice") from None
            else:
                result = manager.remove()
        except Refused as err:
            return self.reply(400, {"reason": err.reason})
        except Exception:  # noqa: BLE001 - internal errors (a damaged file, for example) are not request errors
            LOG.exception("Action failed")
            return self.reply(500, {"reason": "failed"})
        return self.reply(200, result)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    admin = staticmethod(AdminCheck().allowed)


def watch(manager: Manager, stop: threading.Event) -> None:
    stop.wait(60)
    while not stop.is_set():
        try:
            event = manager.tick()
            LOG.info("watch: %s", event.get("state"))
            started = manager.fast_app_update(event)
            if started:
                LOG.info("Link is down; installing Self-hosted Link %s now", started)
        except Exception:  # noqa: BLE001 - keep watching
            LOG.exception("watch pass failed")
        stop.wait(INTERVAL)


# How often to ask Home Assistant to look for new Core and OS versions. Supervisor
# itself looks only once a day; looking hourly lets the update check below see a
# new release within the hour.
VERSION_REFRESH_SECONDS = 3600
CORE_UPDATE_ENTITY = "update.home_assistant_core_update"


def refresh_versions(supervisor) -> None:
    # A requested (not scheduled) refresh of the Core update entity makes Home
    # Assistant ask Supervisor to reload its version information.
    supervisor.call_service("homeassistant", "update_entity", {"entity_id": CORE_UPDATE_ENTITY})


def guard_updates(manager: Manager, gate: Gate, stop: threading.Event) -> None:
    """Check each Core update Home Assistant offers before the owner installs it."""
    stop.wait(90)
    refreshed = float("-inf")
    while not stop.is_set():
        if time.monotonic() - refreshed >= VERSION_REFRESH_SECONDS:
            refreshed = time.monotonic()
            try:
                refresh_versions(gate.supervisor)
                LOG.info("Asked Home Assistant to look for new versions")
                stop.wait(30)  # let Supervisor fetch the version list first
            except Exception as err:  # noqa: BLE001 - Supervisor's daily check still runs
                # Usually Home Assistant is restarting; try again on a later pass.
                refreshed -= VERSION_REFRESH_SECONDS - INTERVAL
                LOG.info("Could not ask Home Assistant to look for new versions (%s)", err)
        try:
            if manager.installed():
                result = gate.run()
                if result.get("state") not in ("no_update", "compatible"):
                    LOG.info("update check: %s %s", result.get("latest"), result.get("state"))
        except Exception:  # noqa: BLE001 - keep checking
            LOG.exception("update check failed")
        stop.wait(INTERVAL)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    here = Path(__file__).resolve().parent
    supervisor = Supervisor()
    manager = Manager(Path("/homeassistant"), here / "shim", Path("/data"), supervisor,
                      os.environ.get("SELFHOST_APP_VERSION", "dev"))
    try:
        supervisor.keep_running()
    except Exception:  # noqa: BLE001
        LOG.warning("Could not enable start on boot, watchdog and auto update")
    stop = threading.Event()
    threading.Thread(target=watch, args=(manager, stop), daemon=True).start()
    if Gate is not None:
        try:
            gate = Gate(supervisor, Path("/data"), os.environ.get("SELFHOST_APP_VERSION", "dev"),
                        failed=manager.failed_versions,
                        server=lambda: (manager.shim_status() or {}).get("server_snitun"))
            threading.Thread(target=guard_updates, args=(manager, gate, stop), daemon=True).start()
        except Exception:  # noqa: BLE001 - the watch still runs
            LOG.exception("Update check unavailable")
    server = Server(("0.0.0.0", 8099), Handler)
    server.token = secrets.token_urlsafe(32)
    server.manager = manager
    server.serve_forever()


if __name__ == "__main__":
    main()
