#!/usr/bin/env python3
"""Self-hosted Cloud app: ingress page plus a background watch loop."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import secrets
import threading

from manager import Manager, Refused
from supervisor import Supervisor

INGRESS_PEER = "172.30.32.2"
MAX_BODY = 65536
INTERVAL = int(os.environ.get("SELFHOST_WATCH_SECONDS", "300"))
LOG = logging.getLogger("selfhost_cloud")

PAGE = """<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Self-hosted Cloud</title><style>
:root{color-scheme:light dark;--accent:light-dark(#006594,#7fd3ff);--line:light-dark(#c8c8c8,#555)}
body{font:16px/1.5 system-ui;max-width:40rem;margin:0 auto;padding:16px;overflow-wrap:anywhere}
section{margin-block:20px;padding-block-start:12px;border-block-start:1px solid var(--line)}
button{min-height:44px;margin:4px 4px 4px 0;padding:8px 14px;font:inherit;border:1px solid var(--line);border-radius:8px}
button.main{background:var(--accent);color:light-dark(#fff,#12212a);border-color:var(--accent)}
input{display:block;margin-block:8px;font:inherit;max-width:100%}dt{font-weight:600}dd{margin:0 0 8px}
[hidden]{display:none}</style>
<main><h1>Self-hosted Cloud</h1><p id="summary" role="status"></p>
<section id="install" hidden><h2 data-t="installTitle"></h2><p data-t="installHelp"></p>
<input id="file" type="file" accept=".json,application/json"><button class="main" id="do-install" data-t="install"></button></section>
<section id="manage" hidden><dl id="facts"></dl><button class="main" id="do-repair" data-t="repair"></button>
<button id="do-remove" data-t="remove"></button></section>
<p id="result" role="status"></p></main>
<script>
const token=TOKEN;const lang=(navigator.language||'en').slice(0,2);
const ALL={en:{installTitle:'Connect to your Cloud server',installHelp:'Choose ha-connection.json from your server administrator. Home Assistant restarts once.',install:'Connect',repair:'Repair',remove:'Disconnect',working:'Working… Home Assistant may restart. Reopen this page in two minutes.',
ok:'Cloud is ready. Sign in under Settings → Home Assistant Cloud.',notInstalled:'Not connected yet.',checking:'Checking…',confirmRemove:'Disconnect and restore the original configuration? Home Assistant restarts.',
core:'Home Assistant',shim:'Cloud connection',server:'Server',lastCheck:'Last check',failed:'Stopped:',
reasons:{previous_setup_app:'An older setup app installed Cloud here. Moving it to this app is not available yet.',custom_cloud_exists:'Another custom Cloud integration is installed.',cloud_login_exists:'A Cloud login already exists; it is kept as is.',cloud_configured:'configuration.yaml already has a cloud: section.',configuration_unreadable:'configuration.yaml could not be read safely.',check_failed:'Home Assistant rejected the configuration; nothing was changed.',logged_in:'Sign out of Cloud first.',configuration_changed:'configuration.yaml changed since setup; edit it by hand or keep the connection.',not_connection_file:'This is not a connection file.',bad_server_address:'The server address in the file is not valid.',fragment_mismatch:'The file was edited; ask for a new one.',bad_keys:'The keys in the file are not valid.',busy:'Another action is running.'}},
ko:{installTitle:'Cloud 서버에 연결',installHelp:'서버 관리자에게 받은 ha-connection.json을 선택하세요. Home Assistant가 한 번 재시작됩니다.',install:'연결',repair:'복구',remove:'연결 해제',working:'작업 중… Home Assistant가 재시작될 수 있습니다. 2분 뒤 이 화면을 다시 여세요.',
ok:'Cloud 준비 완료. 설정 → Home Assistant Cloud에서 로그인하세요.',notInstalled:'아직 연결되지 않았습니다.',checking:'확인 중…',confirmRemove:'연결을 해제하고 원래 설정으로 되돌릴까요? Home Assistant가 재시작됩니다.',
core:'Home Assistant',shim:'Cloud 연결',server:'서버',lastCheck:'마지막 확인',failed:'중지됨:',
reasons:{previous_setup_app:'이전 설치 앱으로 설치된 Cloud가 있습니다. 이 앱으로 옮기는 기능은 아직 없습니다.',custom_cloud_exists:'다른 사용자 정의 Cloud 통합이 설치돼 있습니다.',cloud_login_exists:'기존 Cloud 로그인이 있어 그대로 둡니다.',cloud_configured:'configuration.yaml에 이미 cloud: 설정이 있습니다.',configuration_unreadable:'configuration.yaml을 안전하게 읽을 수 없습니다.',check_failed:'Home Assistant가 설정을 거부해 아무것도 바꾸지 않았습니다.',logged_in:'먼저 Cloud에서 로그아웃하세요.',configuration_changed:'설치 뒤 configuration.yaml이 바뀌었습니다.',not_connection_file:'연결 파일이 아닙니다.',bad_server_address:'파일의 서버 주소가 올바르지 않습니다.',fragment_mismatch:'파일이 수정됐습니다. 새 파일을 받으세요.',bad_keys:'파일의 키가 올바르지 않습니다.',busy:'다른 작업이 진행 중입니다.'}},
ja:{installTitle:'Cloud サーバーに接続',installHelp:'サーバー管理者から受け取った ha-connection.json を選択してください。Home Assistant が一度再起動します。',install:'接続',repair:'修復',remove:'接続解除',working:'処理中… Home Assistant が再起動する場合があります。2 分後にこの画面を開き直してください。',
ok:'Cloud の準備ができました。設定 → Home Assistant Cloud でログインしてください。',notInstalled:'まだ接続されていません。',checking:'確認中…',confirmRemove:'接続を解除して元の設定に戻しますか？Home Assistant が再起動します。',
core:'Home Assistant',shim:'Cloud 接続',server:'サーバー',lastCheck:'最終確認',failed:'停止中:',
reasons:{previous_setup_app:'以前のセットアップアプリで入れた Cloud があります。このアプリへの移行はまだできません。',custom_cloud_exists:'別のカスタム Cloud 統合が入っています。',cloud_login_exists:'既存の Cloud ログインがあるため、そのままにします。',cloud_configured:'configuration.yaml に cloud: 設定があります。',configuration_unreadable:'configuration.yaml を安全に読めません。',check_failed:'設定が拒否されたため何も変更していません。',logged_in:'先に Cloud からログアウトしてください。',configuration_changed:'設定後に configuration.yaml が変更されています。',not_connection_file:'接続ファイルではありません。',bad_server_address:'ファイルのサーバーアドレスが正しくありません。',fragment_mismatch:'ファイルが編集されています。新しいファイルを受け取ってください。',bad_keys:'ファイルの鍵が正しくありません。',busy:'別の処理が実行中です。'}}};const L=ALL[lang]||ALL.en;
document.documentElement.lang=['ko','ja'].includes(lang)?lang:'en';
for(const e of document.querySelectorAll('[data-t]'))e.textContent=L[e.dataset.t]||e.dataset.t;
const $=s=>document.querySelector(s),result=$('#result');
function reason(r){return (L.reasons||{})[r]||r}
async function post(path,body){result.textContent=L.working;for(const b of document.querySelectorAll('button'))b.disabled=true;
 try{const r=await fetch('./'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':token},body:JSON.stringify(body)});const d=await r.json();
  result.textContent=r.ok?L.working:reason(d.reason||'');}catch(_){result.textContent=L.working}
 finally{for(const b of document.querySelectorAll('button'))b.disabled=false;setTimeout(load,4000)}}
function fact(k,v){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=v;$('#facts').append(dt,dd)}
async function load(){$('#summary').textContent=L.checking;try{const s=await (await fetch('./status')).json();
 $('#install').hidden=s.installed;$('#manage').hidden=!s.installed;$('#facts').textContent='';
 if(!s.installed){$('#summary').textContent=L.notInstalled;return}
 const shim=s.shim||{};fact(L.core,shim.core||'-');
 fact(L.shim,shim.state==='failed_closed'?L.failed+' '+shim.reason:(shim.state||'-'));
 fact(L.lastCheck,(s.last&&s.last.at?s.last.at+' · '+s.last.state:'-'));
 $('#summary').textContent=shim.state==='running'?L.ok:(shim.state==='failed_closed'?L.failed+' '+shim.reason:L.checking);
}catch(_){$('#summary').textContent=L.checking}}
$('#do-install').onclick=async()=>{const f=$('#file').files[0];if(!f||f.size>65536){result.textContent=reason('not_connection_file');return}
 try{await post('install',JSON.parse(await f.text()))}catch(_){result.textContent=reason('not_connection_file')}};
$('#do-repair').onclick=()=>post('repair',{});
$('#do-remove').onclick=()=>{if(confirm(L.confirmRemove))post('remove',{})};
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
        if (self.client_address[0] != INGRESS_PEER or self.path not in ("/install", "/repair", "/remove")
                or self.headers.get_all("X-Setup-Token", []) != [self.server.token]):
            return self.reply(403, {"reason": "ingress_only"})
        try:
            if (len(self.headers.get_all("Content-Length", [])) != 1 or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type() != "application/json"):
                raise Refused("bad_request")
            length = int(self.headers["Content-Length"])
            if not 0 < length <= MAX_BODY:
                raise Refused("not_connection_file")
            self.connection.settimeout(15)
            body = self.rfile.read(length)
            manager = self.server.manager
            if self.path == "/install":
                result = manager.install(body)
            elif self.path == "/repair":
                result = manager.repair()
            else:
                result = manager.remove()
        except Refused as err:
            return self.reply(400, {"reason": err.reason})
        except ValueError as err:
            return self.reply(400, {"reason": str(err) or "bad_request"})
        except Exception:  # noqa: BLE001
            LOG.exception("Action failed")
            return self.reply(500, {"reason": "failed"})
        return self.reply(200, result)


class Server(ThreadingHTTPServer):
    daemon_threads = True


def watch(manager: Manager, stop: threading.Event) -> None:
    stop.wait(60)
    while not stop.is_set():
        try:
            event = manager.tick()
            LOG.info("watch: %s", event.get("state"))
        except Exception:  # noqa: BLE001 - keep watching
            LOG.exception("watch pass failed")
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
    server = Server(("0.0.0.0", 8099), Handler)
    server.token = secrets.token_urlsafe(32)
    server.manager = manager
    server.serve_forever()


if __name__ == "__main__":
    main()
