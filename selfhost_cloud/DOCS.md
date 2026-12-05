# Self-hosted Link

Connects Home Assistant's built-in Link (called Home Assistant Cloud before Home Assistant 2026.12) to your own Link server and keeps it working after Home Assistant updates.

## Setup

1. Start this app and open it from the sidebar.
2. Choose `ha-connection.json` from your server administrator and press **Connect**. Home Assistant restarts once.
3. Sign in under **Settings → Home Assistant Link** (called Home Assistant Cloud before 2026.12) with the account from your server administrator.

## What the app does

- Installs a small `custom_components/cloud` that only changes where Link signs in. Everything else is the built-in Link.
- Every five minutes it checks those files and the Link status, puts back anything missing and restarts Home Assistant at most once per update.
- If Home Assistant changes in a way the app does not know, Link stays stopped so your login is safe, and a notification says what you can do.
- Before you install a Home Assistant update, the app reads that release's public Link files (GitHub and PyPI; nothing about your home is sent) and checks them against the same rules. If Link would stop, it presses **Skip** on that update for you and explains why; Home Assistant keeps running as it is. If a newer app version supports that release later, the update is offered again by itself. A skip you set yourself is never undone. To install a held update anyway: **Settings → Updates → Show skipped**.
  Keep automatic updates for Home Assistant Core off; otherwise the app can only warn.
  Home Assistant itself looks for new Core and OS versions once a day; the app asks it to look every hour, so a new release is checked within about an hour.
- If Link is down and only a newer version of this app can fix it, the app installs that version as soon as Home Assistant offers it, instead of waiting the day Home Assistant normally waits before an automatic app update. While Link works, new app versions arrive through the normal automatic update.
- A change that only touches one feature (for example account sign-up, or your own voice services) turns off just that feature, keeps the rest of Link running, and says so in a notification.
- If Link stops after a Home Assistant update and worked on an earlier version, the app page shows **Go back to <version>**. It installs that earlier Home Assistant (a backup is made first) and holds back the newer one. It never goes back to 2026.11.2, and it only acts when you press the button.

## What the Link screens show

Home Assistant's own Link screens stay as they are, with Self-hosted Link wording: the account card says **Self-hosted Link account** and **Self-hosted, no subscription needed**; Nabu Casa account buttons, the subscription thank-you text, external activation, the custom domain tip and Amazon Alexa (not offered) are hidden. Remote access notifications say Self-hosted Link. If Home Assistant changes these screens, they simply show Home Assistant's original text (the subscription line then says "Unknown"); Link keeps working.

**Google Home:** in the Google Home app tap **Add → Works with Google Home**, choose the service your Link server administrator set up (its name may start with "[test]"), and sign in with your Self-hosted Link account. Then turn on Google Home (called Google Assistant on older Home Assistant) under **Settings → Voice assistants**.

Link 화면에는 Self-hosted Link 문구가 보입니다(계정 카드, 구독 필요 없음). Nabu Casa 계정 버튼·후원 문구·외부 활성화·사용자 도메인 안내·Alexa(제공하지 않음)는 숨겨집니다. **Google Home 연결:** Google Home 앱에서 **추가 → Google Home과 호환**을 누르고 Link 서버 관리자가 만든 서비스(이름 앞에 "[test]"가 붙을 수 있음)를 골라 Self-hosted Link 계정으로 로그인한 뒤, **설정 → 음성 어시스턴트**에서 Google Home(이전 Home Assistant에서는 Google Assistant)을 켭니다.

## Running it without a developer

The app is built so that nobody has to change code to keep Link working:

- **Home Assistant Core updates are optional.** The current version keeps working, so when in doubt, do not update. If you do, first open this app: its page shows whether the offered version was checked. Install only a version the app checked; it skips the ones that would stop Link. If the app could not check yet (no internet, or the app is stopped), wait.
- **Home Assistant OS and Supervisor updates** do not change Link and are safe to install.
- **Keep this app on automatic updates** and keep automatic updates for Home Assistant Core off.
- **Link stopped after an update:** press **Go back to <version>** on the app page. If that button is not there, Home Assistant keeps working without Link; restoring the backup made before the update (**Settings → System → Backups**) also brings Link back.
- **"Cannot reach the Link server":** check your home internet. If you run the server yourself, open your cloud provider's console (for Oracle Cloud: cloud.oracle.com → Compute → Instances) and press **Start** if the server is stopped.
- **The app page says the app is stopped:** press **Start** under **Settings → Apps → Self-hosted Link**. Link itself keeps running while the app is stopped, but do not install Home Assistant Core updates until the app runs again.
- **Once a year:** make sure your domain name is renewed (turn on auto-renew at the domain registrar).

## Voice services (optional)

Link speech-to-text and text-to-speech can run on your own Wyoming services.
Under **Voice services** enter `tcp://IP:port` for STT and TTS (and optionally Japanese TTS) on your home network, press **Check** to see that each answers, then **Save voice services**. Home Assistant restarts once. Leave all fields empty and save to turn it off.

음성 서비스(선택): 집 네트워크의 Wyoming STT·TTS 주소(`tcp://IP:포트`)를 넣고 **확인** → **음성 서비스 저장**을 누르면 Home Assistant가 한 번 재시작되고 Link 음성이 그 서비스를 씁니다. 모두 비우고 저장하면 끕니다.

**Disconnect** restores your original `configuration.yaml`. It is available before you sign in to Link.

## Using the official Home Assistant Link for a while

**Use the official Home Assistant Link** switches this Home Assistant to Nabu Casa's official Link, for example to look at it or to use a Nabu Casa subscription. Home Assistant stops and starts once. Self-hosted Link is paused: remote access, Google and voice through your server are off until you come back. Your Self-hosted Link login, certificates and Link settings (`.cloud`, `.storage/cloud` and the `cloud:` block) are moved aside unchanged while Home Assistant is stopped, so signing in to Nabu Casa meanwhile cannot change them.
**Back to Self-hosted Link** puts everything back exactly as it was; whatever the official Link wrote meanwhile is kept aside in `.selfhost-cloud/`, never deleted. If the app or the board restarts in the middle of a switch, the app finishes or undoes it by itself and starts Home Assistant again.

공식 Home Assistant Link 잠시 쓰기: **공식 Home Assistant Link 사용**을 누르면 Home Assistant가 한 번 멈췄다 다시 시작하면서 Nabu Casa의 공식 Link로 바뀝니다. 그동안 Self-hosted Link는 멈추고(서버를 통한 원격 접속·Google·음성 꺼짐), 로그인·인증서·설정은 그대로 보관됩니다. **Self-hosted Link로 돌아가기**를 누르면 전환 전과 똑같이 돌아옵니다.

## Already using the older setup app?

If Link was installed by the older "Self-hosted Cloud setup" app, this app shows **Move to this app**.
It keeps your Link login and `configuration.yaml`, keeps the older copy aside, and restarts Home Assistant once.
If the older copy sends Link voice to your own speech services, those settings move too.
**Undo move** puts the older copy back.

예전 설치 앱으로 Link를 넣었다면 **이 앱으로 옮기기**가 보입니다. 로그인과 설정은 그대로이고, 집 음성 서비스 설정도 함께 옮겨집니다. **옮기기 되돌리기**로 원래대로 돌릴 수 있습니다.

## 한국어

1. 앱을 시작하고 사이드바에서 엽니다.
2. 서버 관리자에게 받은 `ha-connection.json`을 선택하고 **연결**을 누릅니다. Home Assistant가 한 번 재시작됩니다.
3. **설정 → Home Assistant Link**(2026.12 이전 이름 Home Assistant Cloud)에서 받은 계정으로 로그인합니다.

앱은 5분마다 상태를 확인하고, 업데이트 뒤 문제가 있으면 스스로 복구합니다. 알 수 없는 변경이면 로그인을 보호하려고 Link를 멈추고, 할 수 있는 조치를 알림으로 알려 줍니다.

Home Assistant 업데이트가 뜨면, 설치하기 전에 앱이 그 버전의 공개 Link 파일(GitHub·PyPI, 집 정보는 보내지 않음)을 같은 규칙으로 검사합니다. Link가 멈출 버전이면 그 업데이트를 대신 **건너뛰기**하고 이유를 알립니다. Home Assistant는 지금 버전으로 계속 동작합니다. 나중에 새 앱 버전이 그 버전을 지원하면 업데이트가 저절로 다시 표시됩니다. 직접 건너뛴 업데이트는 건드리지 않습니다. 그래도 설치하려면 **설정 → 업데이트 → 건너뛴 항목 표시**에서 설치하세요. Home Assistant Core의 자동 업데이트는 꺼 두세요. 켜져 있으면 앱은 경고만 할 수 있습니다. Home Assistant는 새 Core·OS 버전을 하루에 한 번만 확인하지만, 앱이 1시간마다 확인을 요청하므로 새 버전은 약 1시간 안에 검사됩니다.

Link가 멈춰 있고 이 앱의 새 버전만 고칠 수 있는 상황이면, Home Assistant가 새 앱을 알려 주는 즉시 앱이 직접 설치합니다(평소의 자동 업데이트는 하루를 기다립니다). Link가 정상일 때는 평소대로 자동 업데이트로 받습니다.

기능 하나에만 영향을 주는 변경(예: 계정 가입, 집 음성 서비스)이면 그 기능만 끄고 나머지 Link는 계속 동작하며 알림으로 알려 줍니다.

Home Assistant 업데이트 뒤 Link가 멈췄고 이전 버전에서는 동작했다면, 앱 화면에 **<버전>(으)로 되돌리기**가 나타납니다. 누르면 먼저 백업한 뒤 이전 Home Assistant를 설치하고 새 버전은 보류합니다. 2026.11.2로는 절대 되돌리지 않고, 버튼을 눌렀을 때만 동작합니다.

### 개발자 없이 운영하기

코드를 고치는 사람이 없어도 Link가 계속 동작하도록 만들어져 있습니다.

- **Home Assistant Core 업데이트는 안 해도 됩니다.** 지금 버전으로 계속 동작하니, 망설여지면 하지 마세요. 할 때는 먼저 이 앱을 열어 떠 있는 버전을 앱이 검사했는지 보고, 검사를 마친 버전만 설치하세요. Link를 멈추게 할 버전은 앱이 건너뜁니다. 앱이 아직 검사하지 못했으면(인터넷 문제, 앱 멈춤) 기다리세요.
- **Home Assistant OS·Supervisor 업데이트**는 Link를 바꾸지 않으므로 설치해도 됩니다.
- **이 앱의 자동 업데이트는 켜 두고**, Home Assistant Core의 자동 업데이트는 꺼 두세요.
- **업데이트 뒤 Link가 멈췄다는 알림:** 앱 화면의 **<버전>(으)로 되돌리기**를 누르세요. 그 버튼이 없어도 Home Assistant는 Link 없이 계속 동작합니다. 업데이트 전에 만들어진 백업을 복원해도(**설정 → 시스템 → 백업**) Link가 돌아옵니다.
- **"Link 서버에 연결되지 않음" 알림:** 집 인터넷을 확인하세요. 서버를 직접 운영한다면 클라우드 콘솔(Oracle Cloud: cloud.oracle.com → 컴퓨트 → 인스턴스)에서 서버가 중지돼 있으면 **시작**을 누르세요.
- **앱이 멈춰 있을 때:** **설정 → 앱 → Self-hosted Link**에서 **시작**을 누르세요. 앱이 멈춰 있어도 Link 자체는 계속 동작하지만, 앱이 다시 켜질 때까지 Home Assistant Core 업데이트는 하지 마세요.
- **1년에 한 번:** 도메인 이름이 갱신됐는지 확인하세요(도메인 등록 업체에서 자동 갱신을 켜 두세요).
