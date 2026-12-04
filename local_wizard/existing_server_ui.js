'use strict';
const host = document.getElementById('host'), ca = document.getElementById('ca'), jwt = document.getElementById('jwt');
const status = document.getElementById('status'), trust = document.getElementById('trust'), download = document.getElementById('download');
const fingerprints = document.getElementById('fingerprints'), comparison = document.getElementById('comparison');
const caExpected = document.getElementById('ca-expected'), jwtExpected = document.getElementById('jwt-expected');
const normalized = value => value.replace(/[:\s]/g, '').toLowerCase();
function fingerprintsMatch() { return prepared && /^[a-f0-9]{64}$/.test(normalized(caExpected.value)) && normalized(caExpected.value) === normalized(prepared.caFingerprint) && /^[a-f0-9]{64}$/.test(normalized(jwtExpected.value)) && normalized(jwtExpected.value) === normalized(prepared.jwtFingerprint); }
function updateTrust() {
  const expected = [caExpected.value, jwtExpected.value].map(normalized);
  const calculated = prepared && [prepared.caFingerprint, prepared.jwtFingerprint].map(normalized);
  trust.disabled = !fingerprintsMatch();
  if (trust.disabled) trust.checked = false;
  download.disabled = trust.disabled || !trust.checked;
  let message = '';
  if (calculated && expected.some(Boolean)) {
    const [caMatch, jwtMatch] = expected.map((value, index) => value === calculated[index]);
    if (caMatch && jwtMatch) {
      message = '두 지문이 일치합니다. 확인란을 선택하면 연결 파일을 다운로드할 수 있습니다.';
    } else if (expected.some(value => !/^[a-f0-9]{64}$/.test(value))) {
      message = '각 지문에 16진수 64자리를 입력하세요. 콜론과 공백은 허용됩니다.';
    } else {
      const mismatched = !caMatch && !jwtMatch ? '두 지문이' : !caMatch ? 'CA 인증서 지문이' : 'JWT 공개키 지문이';
      message = mismatched + ' 일치하지 않습니다. 관리자에게 받은 값을 다시 확인하세요.';
    }
  }
  if (comparison.textContent !== message) comparison.textContent = message;
}
for (const input of [caExpected, jwtExpected]) input.addEventListener('input', updateTrust);
let prepared = null, revision = 0;
function reset() {
  revision++;
  prepared = null;
  trust.checked = false;
  trust.disabled = true;
  download.disabled = true;
  for (const input of [caExpected, jwtExpected]) {
    input.disabled = true;
    input.value = '';
  }
  for (const output of [status, fingerprints, comparison]) output.textContent = '';
}
for (const input of [host, ca, jwt]) input.addEventListener('input', reset);
document.getElementById('check').addEventListener('click', async () => {
  reset();
  const current = revision;
  try {
    try { ExistingServer.hostname(host.value.trim()); } catch (_) {
      throw new Error('https://, 포트, 경로를 빼고 영문 소문자 호스트 이름을 입력하세요.');
    }
    const [caFile] = ca.files, [jwtFile] = jwt.files;
    if (!caFile || !jwtFile) throw new Error('CA 인증서와 JWT 공개키 파일을 모두 선택하세요.');
    if (caFile.size > 8192 || jwtFile.size > 8192) throw new Error('각 공개 파일은 8 KiB 이하여야 합니다. 관리자에게 올바른 파일을 요청하세요.');
    if (!globalThis.crypto?.subtle) throw new Error('최신 Chrome 또는 Edge에서 이 파일을 다시 여세요.');
    let result;
    try {
      result = await ExistingServer.build(host.value.trim(), await caFile.text(), await jwtFile.text());
    } catch (_) {
      throw new Error('CA 인증서 PEM과 2048비트 이상 RSA JWT 공개키 PEM을 다시 선택하세요.');
    }
    if (current !== revision) return;
    prepared = result;
    fingerprints.textContent = 'CA 인증서 DER SHA-256\n' + prepared.caFingerprint + '\nJWT 공개키 DER SHA-256\n' + prepared.jwtFingerprint;
    status.textContent = '지문을 계산했습니다. 다음 단계에서 관리자에게 받은 지문을 입력하세요.';
    caExpected.disabled = false; jwtExpected.disabled = false; updateTrust();
  } catch (error) { if (current !== revision) return; status.textContent = '확인 실패: ' + error.message; }
});
trust.addEventListener('change', updateTrust);
download.addEventListener('click', () => {
  if (!fingerprintsMatch() || !trust.checked) return;
  const blob = new Blob([JSON.stringify(prepared.connection, null, 2) + '\n'], {type:'application/json'});
  const url = URL.createObjectURL(blob), link = document.createElement('a');
  link.href = url; link.download = 'ha-connection.json'; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
});
