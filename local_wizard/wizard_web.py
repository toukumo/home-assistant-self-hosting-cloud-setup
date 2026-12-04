#!/usr/bin/env python3
"""One-shot loopback-only web form for preparing a new installation package."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
import webbrowser

from stage_ha import parse_object, collect
from wizard import KNOWN, assemble

MAX_BODY = 8192
PAGE = '''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Link setup preparation</title>
<style>body{font:16px system-ui;background:#f4f7f9;color:#17202a;max-width:36rem;margin:3rem auto;padding:0 1rem}form{background:white;padding:1.5rem;border-radius:12px}label{display:block;margin:1rem 0 .35rem}input{box-sizing:border-box;width:100%;padding:.7rem;font:inherit}button{margin-top:1.2rem;padding:.7rem 1.2rem;font:inherit}#status{white-space:pre-wrap}</style>
<label for="language">Language / 언어 / 言語</label><select id="language"><option value="en">English</option><option value="ko">한국어</option><option value="ja">日本語</option></select>
<h1 data-t="title">Link setup preparation</h1><p data-t="intro">Prepare files for a new Link server and Home Assistant. Deployment and public DNS are separate steps.</p>
<p data-t="voice">Speech recognition and voice playback require separate configured voice services; this setup does not install them.</p>
<form id="setup"><label for="api" data-t="api">Link API hostname</label><input id="api" required autocomplete="off">
<label for="remote" data-t="remote">Home Assistant remote hostname</label><input id="remote" required autocomplete="off">
<label for="email" data-t="email">Link account email</label><input id="email" type="email" required autocomplete="email">
<label for="password" data-t="password">Link account password</label><input id="password" type="password" required minlength="12" maxlength="256" autocomplete="new-password">
<label for="confirm" data-t="confirm">Confirm password</label><input id="confirm" type="password" required minlength="12" maxlength="256" autocomplete="new-password">
<fieldset><legend data-t="voice_optional">Optional local voice services</legend><p data-t="voice_help">Enter the private IP addresses of existing Wyoming STT and TTS services. Both are required to enable Link voice.</p><label for="stt" data-t="stt">Speech recognition service</label><input id="stt" placeholder="tcp://192.168.1.10:10300" autocomplete="off"><label for="tts" data-t="tts">Voice output service</label><input id="tts" placeholder="tcp://192.168.1.10:10200" autocomplete="off"><label for="tts_ja" data-t="tts_ja">Japanese voice output (optional)</label><input id="tts_ja" placeholder="tcp://192.168.1.10:10201" autocomplete="off"></fieldset><button id="submit" type="submit" data-t="submit">Prepare setup</button><p id="status" role="status"></p></form>
<script>
const csrf=TOKEN;const form=document.querySelector('#setup'),status=document.querySelector('#status');
const words={en:{title:'Link setup preparation',intro:'Prepare files for a new Link server and Home Assistant. Deployment and public DNS are separate steps.',voice:'Speech recognition and voice playback require separate configured voice services; this setup does not install them.',voice_optional:'Optional local voice services',voice_help:'Enter the private IP addresses of existing Wyoming STT and TTS services. Both are required to enable Link voice.',stt:'Speech recognition service',tts:'Voice output service',tts_ja:'Japanese voice output (optional)',api:'Link API hostname',remote:'Home Assistant remote hostname',email:'Link account email',password:'Link account password',confirm:'Confirm password',submit:'Prepare setup',mismatch:'Passwords do not match.',working:'Preparing…',done:'Prepared. Return to the terminal for the output location and next steps.',failed:'Preparation failed. Check the values and destination, then retry.',offline:'Could not reach the setup service.'},
ko:{title:'Link 설정 준비',intro:'새 Link 서버와 Home Assistant에 필요한 파일을 준비합니다. 배포와 공개 DNS 설정은 별도 단계입니다.',voice:'음성 인식과 음성 응답에는 별도로 구성된 음성 서비스가 필요합니다. 이 설정에서 자동 설치하지 않습니다.',voice_optional:'로컬 음성 서비스 선택 사항',voice_help:'기존 Wyoming 음성 인식과 음성 합성 서비스의 사설 IP를 입력하세요. Link 음성을 사용하려면 둘 다 필요합니다.',stt:'음성 인식 서비스',tts:'음성 응답 서비스',tts_ja:'일본어 음성 응답 서비스 (선택)',api:'Link API 호스트 이름',remote:'Home Assistant 원격 호스트 이름',email:'Link 계정 이메일',password:'Link 계정 비밀번호',confirm:'비밀번호 확인',submit:'설정 준비',mismatch:'비밀번호가 일치하지 않습니다.',working:'준비 중…',done:'준비가 완료됐습니다. 터미널에서 결과 위치와 다음 단계를 확인하세요.',failed:'준비하지 못했습니다. 입력값과 저장 위치를 확인한 후 다시 시도하세요.',offline:'설정 준비 서비스에 연결할 수 없습니다.'},
ja:{title:'Link 設定の準備',intro:'新しい Link サーバーと Home Assistant のファイルを準備します。デプロイと公開 DNS の設定は別の手順です。',voice:'音声認識と音声応答には別途設定した音声サービスが必要です。この設定では自動インストールしません。',voice_optional:'ローカル音声サービス（任意）',voice_help:'既存の Wyoming 音声認識と音声合成サービスのプライベート IP を入力してください。Link 音声には両方が必要です。',stt:'音声認識サービス',tts:'音声応答サービス',tts_ja:'日本語音声応答（任意）',api:'Link API のホスト名',remote:'Home Assistant リモートのホスト名',email:'Link アカウントのメールアドレス',password:'Link アカウントのパスワード',confirm:'パスワードを確認',submit:'設定を準備',mismatch:'パスワードが一致しません。',working:'準備中…',done:'準備が完了しました。ターミナルで出力先と次の手順を確認してください。',failed:'準備に失敗しました。入力内容と保存先を確認して再試行してください。',offline:'設定サービスに接続できません。'}};
const language=document.querySelector('#language');language.value=words[navigator.language.slice(0,2)]?navigator.language.slice(0,2):'en';
function translate(){document.documentElement.lang=language.value;for(const e of document.querySelectorAll('[data-t]'))e.textContent=words[language.value][e.dataset.t];}language.addEventListener('change',translate);translate();
form.addEventListener('submit',async e=>{e.preventDefault();const get=id=>document.getElementById(id).value;
if(get('password')!==get('confirm')){status.textContent=words[language.value].mismatch;return;}
const button=document.querySelector('#submit');button.disabled=true;status.textContent=words[language.value].working;
try{const response=await fetch('/prepare',{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':csrf},body:JSON.stringify({api:get('api'),remote:get('remote'),email:get('email'),password:get('password'),stt:get('stt'),tts:get('tts'),tts_ja:get('tts_ja')})});
const result=await response.json();status.textContent=words[language.value][result.ok?'done':'failed'];
if(result.ok){document.querySelector('#password').value='';document.querySelector('#confirm').value='';}else{button.disabled=false;}}
catch(_){status.textContent=words[language.value].offline;button.disabled=false;}});
</script></html>'''


class SetupServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    def __init__(self, output, candidate, version, allow_voice=True):
        super().__init__(('127.0.0.1', 0), SetupHandler)
        self.output, self.candidate, self.version = Path(output), Path(candidate), version
        self.allow_voice = allow_voice
        self.token = secrets.token_urlsafe(32)
        self.launch_secret = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.completed = False
    def handle_error(self, _request, _client_address):
        # A disconnected browser must not dump a request or traceback to logs.
        pass


class SetupHandler(BaseHTTPRequestHandler):
    timeout = 10
    def log_message(self, _format, *_args): pass
    def _headers(self, status, content_type, length):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
    def _reply(self, status, payload):
        body=json.dumps(payload).encode('utf-8');self._headers(status,'application/json',len(body));self.wfile.write(body)
    def _host_ok(self):
        return self.headers.get_all('Host',[]) == [f'127.0.0.1:{self.server.server_port}']
    def do_GET(self):
        expected='/' + self.server.launch_secret
        if not self._host_ok() or not hmac.compare_digest(self.path.encode('utf-8'),expected.encode('ascii')): self._reply(404,{'ok':False});return
        page=PAGE.replace('TOKEN',json.dumps(self.server.token),1)
        if not self.server.allow_voice:
            page=page.replace('<fieldset>', '<fieldset hidden>')
            page=page.replace('Prepare files for a new Link server and Home Assistant. Deployment and public DNS are separate steps.', 'Prepare a separate Link backend account and a new Home Assistant connection for an existing host. Deployment and DNS are separate steps.')
            page=page.replace('새 Link 서버와 Home Assistant에 필요한 파일을 준비합니다. 배포와 공개 DNS 설정은 별도 단계입니다.', '기존 서버에서 사용할 독립 Link 백엔드 계정과 새 Home Assistant 연결 파일을 준비합니다. 배포와 DNS 설정은 별도 단계입니다.')
            page=page.replace('新しい Link サーバーと Home Assistant のファイルを準備します。デプロイと公開 DNS の設定は別の手順です。', '既存ホスト用の独立 Link バックエンドと新しい Home Assistant 接続を準備します。デプロイと DNS 設定は別の手順です。')
        body=page.encode('utf-8')
        self._headers(200,'text/html; charset=utf-8',len(body));self.wfile.write(body)
    def do_POST(self):
        origin=f'http://127.0.0.1:{self.server.server_port}'
        token=self.headers.get('X-Setup-Token','')
        if (not self._host_ok() or self.path != '/prepare' or self.headers.get_all('Origin',[]) != [origin]
                or not hmac.compare_digest(token.encode('utf-8'),self.server.token.encode('ascii'))
                or self.headers.get_content_type() != 'application/json'):
            self._reply(403,{'ok':False});return
        try:
            if len(self.headers.get_all('Content-Length',[])) != 1 or self.headers.get('Transfer-Encoding'):
                raise ValueError('invalid framing')
            n=int(self.headers.get('Content-Length',''))
            if n<=0 or n>MAX_BODY: raise ValueError('invalid body')
            self.connection.settimeout(10)
            data=parse_object(self.rfile.read(n))
            required={'api','remote','email','password'}
            if not required <= set(data) or set(data)-required-{'stt','tts','tts_ja'} or any(not isinstance(x,str) for x in data.values()):
                raise ValueError('invalid fields')
            chosen={k:data.get(k,'').strip() for k in ('stt','tts','tts_ja')}
            voice={k:v for k,v in chosen.items() if v} or None
            if voice is not None and not self.server.allow_voice:raise ValueError('voice not supported for this setup')
            if voice is not None and not {'stt','tts'} <= set(voice):raise ValueError('select both voice services')
        except (ValueError, OSError):
            self._reply(400,{'ok':False});return
        with self.server.lock:
            if self.server.completed:
                self._reply(409,{'ok':False});return
            try:
                assemble(self.server.output,self.server.candidate,self.server.version,
                         data['api'],data['remote'],data['email'],data['password'],voice=voice)
            except Exception:
                self._reply(400,{'ok':False});return
            finally:
                data['password']=''
            self.server.completed=True
        try:
            self._reply(200,{'ok':True})
        finally:
            threading.Thread(target=self.server.shutdown,daemon=True).start()


def main(packaged_root=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--core-version',required=True,choices=sorted(KNOWN))
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--candidate',type=Path)
    p.add_argument('--no-browser',action='store_true')
    a=p.parse_args()
    local_root = Path(packaged_root).resolve() if packaged_root is not None else None
    candidate_base = (local_root/'selfhost_cloud_setup/runtime/deployment/bootstrap/candidates'
                      if local_root is not None else Path(__file__).resolve().parent/'candidates')
    candidate=a.candidate or candidate_base/('core-'+a.core_version)/'cloud'
    try:
        if collect(candidate)[1]!=KNOWN[a.core_version]:raise ValueError('Candidate does not match the tested version')
        output=a.output.absolute()
        if output.resolve().is_relative_to(local_root or Path(__file__).resolve().parents[2]):raise ValueError('Choose a private destination outside the source repository')
        if a.output.exists() or a.output.is_symlink():raise ValueError('Output already exists')
        if output.parent.is_symlink() or not output.parent.is_dir():raise ValueError('Invalid output parent')
        server=SetupServer(a.output,candidate,a.core_version,allow_voice=local_root is None)
    except (ValueError,OSError) as e:p.exit(1,f'Cannot start preparation: {e}\n')
    url=f'http://127.0.0.1:{server.server_port}/{server.launch_secret}'
    print(f'Open {url} on this computer. The form closes after successful preparation.',flush=True)
    if not a.no_browser:webbrowser.open(url)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
    if server.completed:print(f'Prepared {a.output}. No service was installed or started.')

if __name__=='__main__':main()
