# Self-hosted Cloud

Connects the built-in Home Assistant Cloud to your own Cloud server and keeps it working after Home Assistant updates.

## Setup

1. Start this app and open it from the sidebar.
2. Choose `ha-connection.json` from your server administrator and press **Connect**. Home Assistant restarts once.
3. Sign in under **Settings → Home Assistant Cloud** with the account from your server administrator.

## What the app does

- Installs a small `custom_components/cloud` that only changes where Cloud signs in. Everything else is the built-in Cloud.
- Every five minutes it checks those files and the Cloud status, puts back anything missing and restarts Home Assistant at most once per update.
- If Home Assistant changes in a way the app does not know yet, Cloud stays stopped so your login is safe, and a notification asks you to update this app.

## Voice services (optional)

Cloud speech-to-text and text-to-speech can run on your own Wyoming services.
Under **Voice services** enter `tcp://IP:port` for STT and TTS (and optionally Japanese TTS) on your home network, press **Check** to see that each answers, then **Save voice services**. Home Assistant restarts once. Leave all fields empty and save to turn it off.

음성 서비스(선택): 집 네트워크의 Wyoming STT·TTS 주소(`tcp://IP:포트`)를 넣고 **확인** → **음성 서비스 저장**을 누르면 Home Assistant가 한 번 재시작되고 Cloud 음성이 그 서비스를 씁니다. 모두 비우고 저장하면 끕니다.

**Disconnect** restores your original `configuration.yaml`. It is available before you sign in to Cloud.

## Already using the older setup app?

If Cloud was installed by the older "Self-hosted Cloud setup" app, this app shows **Move to this app**.
It keeps your Cloud login and `configuration.yaml`, keeps the older copy aside, and restarts Home Assistant once.
If the older copy sends Cloud voice to your own speech services, those settings move too.
**Undo move** puts the older copy back.

예전 설치 앱으로 Cloud를 넣었다면 **이 앱으로 옮기기**가 보입니다. 로그인과 설정은 그대로이고, 집 음성 서비스 설정도 함께 옮겨집니다. **옮기기 되돌리기**로 원래대로 돌릴 수 있습니다.

## 한국어

1. 앱을 시작하고 사이드바에서 엽니다.
2. 서버 관리자에게 받은 `ha-connection.json`을 선택하고 **연결**을 누릅니다. Home Assistant가 한 번 재시작됩니다.
3. **설정 → Home Assistant Cloud**에서 받은 계정으로 로그인합니다.

앱은 5분마다 상태를 확인하고, 업데이트 뒤 문제가 있으면 스스로 복구합니다. 알 수 없는 변경이면 로그인을 보호하려고 Cloud를 멈추고 앱 업데이트를 알립니다.
