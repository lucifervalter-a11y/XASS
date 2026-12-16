'use strict';
const { spawn } = require('node:child_process');
const readline = require('node:readline');
const assert = require('node:assert/strict');
const Channel = require('../../assets/miniapp-channel.js');
const Transfer = require('../../assets/miniapp-transfer.js');

const port = Number(process.argv[2]);
const native = spawn(process.argv[3], [process.argv[4], String(port)], { stdio: ['pipe', 'pipe', 'inherit'] });
const timeout = setTimeout(() => { native.kill(); process.exitCode = 1; }, 40000);
let receivedSas = '', ownSas = '', received = false, done = false;
const bytes = Uint8Array.from({ length: 149823 }, (_, i) => i % 239);
function verify() {
  if (!receivedSas || !ownSas) return;
  assert.equal(ownSas, receivedSas);
  native.stdin.write(ownSas + '\n');
  channel.confirm().catch(fail);
}
function fail(error) {
  console.error(error.message.slice(0, 85));
  process.exitCode = 1;
  native.kill();
  channel.close();
}
const request = async (action, body, signal) => {
  const res = await fetch('http://127.0.0.1:' + port + '/api/mini/link/' + action, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal
  });
  if (!res.ok) throw Object.assign(Error('http ' + res.status), { terminal: true });
  return res.json();
};
const channel = new Channel(request, {
  compare(sas) { ownSas = sas; verify(); },
  ready() {
    channel.send({ type: 'text', value: 'Проверка' })
      .then(() => transfer.offer(new File([bytes], 'file.bin'))).catch(fail);
  },
  message(msg) {
    if (msg.type === 'text') {
      assert.equal(msg.value, 'Готово');
      done = true;
      channel.close();
      return;
    }
    return transfer.receive(msg);
  },
  offline() {},
  close() { if (!done) process.exitCode = 1; }
});
const transfer = new Transfer(msg => channel.send(msg), file => {
  if (file?.phase === 'done') transfer.reset();
  if (file?.phase === 'offered') transfer.accept();
  if (file?.phase === 'saved') {
    file.blob.arrayBuffer().then(buffer => {
      assert.deepEqual(new Uint8Array(buffer), bytes);
      received = true;
    }).catch(fail);
  }
}, fail);
readline.createInterface({ input: native.stdout }).on('line', line => {
  if (line.startsWith('ROOM ')) channel.connect(line.slice(5)).catch(fail);
  else if (line.startsWith('SAS ')) { receivedSas = line.slice(4); verify(); }
  else console.log(line);
});
native.on('exit', code => {
  clearTimeout(timeout);
  channel.close();
  if (code !== 0 || !done || !received) process.exitCode = 1;
});
