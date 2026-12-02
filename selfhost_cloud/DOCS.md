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

**Disconnect** restores your original `configuration.yaml`. It is available before you sign in to Cloud.

## 한국어

1. 앱을 시작하고 사이드바에서 엽니다.
2. 서버 관리자에게 받은 `ha-connection.json`을 선택하고 **연결**을 누릅니다. Home Assistant가 한 번 재시작됩니다.
3. **설정 → Home Assistant Cloud**에서 받은 계정으로 로그인합니다.

앱은 5분마다 상태를 확인하고, 업데이트 뒤 문제가 있으면 스스로 복구합니다. 알 수 없는 변경이면 로그인을 보호하려고 Cloud를 멈추고 앱 업데이트를 알립니다.
