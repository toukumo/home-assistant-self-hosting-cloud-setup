"""Early warning for the published app repository (runs in GitHub Actions).

Checks the newest Home Assistant Core release and the newest beta with the same
rules every home's app uses before an update, and opens one GitHub issue per
version that would stop Self-hosted Link or limit a feature. A beta usually comes about a
week before the release, so a problem shows up before any home is offered it.
Homes never depend on this: each one checks and holds updates by itself.

Usage: python early_warning.py <app dir> [--dry-run]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request

CORE_PYPI = "https://pypi.org/pypi/homeassistant/json"
STABLE = re.compile(r"\d{4}\.\d{1,2}\.\d{1,3}")
BETA = re.compile(r"\d{4}\.\d{1,2}\.\d{1,3}b\d{1,3}")
# The tunnel protocol the self-hosted servers speak (server.py SNITUN_NEWEST).
SERVER_MAX = int(os.environ.get("SERVER_MAX_PROTOCOL", "2"))


def key(version: str) -> tuple:
    main, _, beta = version.partition("b")
    return tuple(int(part) for part in main.split(".")) + ((int(beta),) if beta else (10 ** 6,))


def candidates(releases: list[str]) -> list[str]:
    """The newest release, and the newest beta when it is ahead of that release."""
    stable = sorted((v for v in releases if STABLE.fullmatch(v)), key=key)
    betas = sorted((v for v in releases if BETA.fullmatch(v)), key=key)
    picked = stable[-1:]
    if betas and (not stable or key(betas[-1]) > key(stable[-1])):
        picked.append(betas[-1])
    return picked


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def report(version: str, blocking: list[str], warnings: list[str], dry_run: bool) -> None:
    kind = "would stop Self-hosted Link" if blocking else "limits a Self-hosted Link feature"
    title = f"Home Assistant {version} {kind}"
    # Issues opened before the rename to Self-hosted Link still count as the same issue.
    legacy = title.replace("Self-hosted Link", "Self-hosted Cloud")
    if dry_run:
        print("ISSUE:", title, blocking or warnings)
        return
    existing = json.loads(gh("issue", "list", "--state", "all", "--search",
                             f'"Home Assistant {version}" in:title',
                             "--json", "title", "--limit", "50"))
    if any(item.get("title") in (title, legacy) for item in existing):
        return
    reasons = "\n".join(f"- `{reason}`" for reason in (blocking or warnings))
    body = (f"The early-warning check read the public Link (cloud) files of Home Assistant {version} "
            f"and found:\n\n{reasons}\n\n"
            + ("Homes keep working: each home's app holds this update back by itself "
               "(Home Assistant Core auto-update must be off). Supporting this version needs a "
               "new app release.\n\n"
               if blocking else
               "Link keeps running on this version; only the feature above is turned off until a "
               "new app release supports it.\n\n")
            + ("한국어: 각 집의 앱이 이 업데이트를 스스로 보류하므로 집은 지금 버전으로 계속 동작합니다. "
               "이 버전을 지원하려면 새 앱 버전이 필요합니다."
               if blocking else
               "한국어: Link는 이 버전에서도 동작하고, 위 기능만 새 앱 버전이 나올 때까지 꺼집니다."))
    gh("issue", "create", "--title", title, "--body", body)


def main() -> int:
    app_dir = sys.argv[1]
    dry_run = "--dry-run" in sys.argv
    sys.path.insert(0, app_dir)
    import sdk_check  # noqa: E402
    import update_gate  # noqa: E402

    request = urllib.request.Request(CORE_PYPI, headers={"User-Agent": update_gate.USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        releases = list(json.load(response).get("releases", {}))
    failed = 0
    for version in candidates(releases):
        try:
            reasons = update_gate.evaluate(version, update_gate.fetch, {}, SERVER_MAX)
        except update_gate.Inconclusive as err:
            print(f"{version}: not checked ({err}); next run tries again")
            continue
        blocking = sdk_check.blocking(reasons)
        warnings = [r for r in reasons if r not in blocking]
        print(f"{version}: blocking={blocking} warnings={warnings}")
        if not blocking and BETA.fullmatch(version):
            warnings = []  # a limited feature is reported once, for the release itself
        if blocking or warnings:
            try:
                report(version, blocking, warnings, dry_run)
            except subprocess.CalledProcessError as err:
                print(f"could not open the issue: {err.stderr}")
                failed = 1
    return failed


if __name__ == "__main__":
    sys.exit(main())
