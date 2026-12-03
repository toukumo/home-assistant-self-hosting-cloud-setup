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
- Before you install a Home Assistant update, the app reads that release's public Cloud files (GitHub and PyPI; nothing about your home is sent) and checks them against the same rules. If Cloud would stop, it presses **Skip** on that update for you and explains why; Home Assistant keeps running as it is. When an app update supports that version, the update is offered again by itself. A skip you set yourself is never undone. To install a held update anyway: **Settings → Updates → Show skipped**.
  Keep automatic updates for Home Assistant Core off; otherwise the app can only warn.
- A change that only touches one feature (for example account sign-up, or your own voice services) turns off just that feature, keeps the rest of Cloud running, and says so in a notification.
- If Cloud stops after a Home Assistant update and worked on an earlier version, the app page shows **Go back to <version>**. It installs that earlier Home Assistant (a backup is made first) and holds back the newer one until an app update supports it. It never goes back to 2026.11.2, and it only acts when you press the button. You can also simply wait for the app update.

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

Home Assistant 업데이트가 뜨면, 설치하기 전에 앱이 그 버전의 공개 Cloud 파일(GitHub·PyPI, 집 정보는 보내지 않음)을 같은 규칙으로 검사합니다. Cloud가 멈출 버전이면 그 업데이트를 대신 **건너뛰기**하고 이유를 알립니다. Home Assistant는 지금 버전으로 계속 동작합니다. 앱 업데이트가 그 버전을 지원하면 업데이트가 저절로 다시 표시됩니다. 직접 건너뛴 업데이트는 건드리지 않습니다. 그래도 설치하려면 **설정 → 업데이트 → 건너뛴 항목 표시**에서 설치하세요. Home Assistant Core의 자동 업데이트는 꺼 두세요. 켜져 있으면 앱은 경고만 할 수 있습니다.

기능 하나에만 영향을 주는 변경(예: 계정 가입, 집 음성 서비스)이면 그 기능만 끄고 나머지 Cloud는 계속 동작하며 알림으로 알려 줍니다.

Home Assistant 업데이트 뒤 Cloud가 멈췄고 이전 버전에서는 동작했다면, 앱 화면에 **<버전>(으)로 되돌리기**가 나타납니다. 누르면 먼저 백업한 뒤 이전 Home Assistant를 설치하고, 앱 업데이트가 지원할 때까지 새 버전을 보류합니다. 2026.11.2로는 절대 되돌리지 않고, 버튼을 눌렀을 때만 동작합니다. 앱 업데이트를 기다려도 됩니다.
