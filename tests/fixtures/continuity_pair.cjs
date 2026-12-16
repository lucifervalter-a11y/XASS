'use strict';
const assert = require('node:assert/strict');
const Channel = require('../../assets/miniapp-channel.js');
const xaips = require('../../assets/miniapp-xaips.js');
const url = 'http://127.0.0.1:' + Number(process.argv[2]) + '/api/mini/link/';
let lost = false, retried = false, lastBox;
async function request(action, body, signal) {
  const res = await fetch(url + action, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    signal, body: JSON.stringify(body)
  });
  if (!res.ok) throw Object.assign(Error('http ' + res.status), { terminal: true });
  const result = await res.json();
  if (body.seq === 3 && !lost) {
    lastBox = body.box;
    lost = true;
    throw Error('simulate lost acknowledgement');
  }
  if (body.seq === 3 && body.box === lastBox) retried = true;
  return result;
}
async function wait(condition) {
  const end = Date.now() + 12000;
  while (!condition()) {
    if (Date.now() > end) throw Error('timed out');
    await new Promise(resolve => setTimeout(resolve, 25));
  }
}
const device = () => {
  const state = { messages: [], outages: [] };
  state.channel = new Channel(request, {
    code(room) { state.room = room; },
    compare(sas) { state.sas = sas; },
    ready() { state.ready = true; },
    message(m) { state.messages.push(m); },
    offline(v) { state.outages.push(v); },
    close(reason) { state.closed = reason; }
  });
  return state;
};
async function main() {
  const a = device(), b = device();
  try {
    await a.channel.connect();
    await b.channel.connect(a.room);
    await wait(() => a.sas && b.sas);
    assert.equal(a.sas, b.sas);
    await a.channel.confirm();
    await assert.rejects(a.channel.send({ type: 'text', value: 'too early' }));
    await b.channel.confirm();
    await wait(() => a.ready && b.ready);
    const bytes = crypto.getRandomValues(new Uint8Array(48 * 1024));
    const packets = Array.from({ length: 8 }, (_, i) =>
      ({ type: 'file', i, data: xaips.encode(bytes) }));
    await Promise.all(packets.map(m => a.channel.send(m)));
    await wait(() => b.messages.length === packets.length);
    assert.deepEqual(b.messages, packets);
    assert.ok(lost && retried);
    assert.deepEqual(a.outages, [true, false]);
    await b.channel.send({ type: 'text', value: 'Получено' });
    await wait(() => a.messages.length === 1);
    assert.equal(a.messages[0].value, 'Получено');
    b.channel.close();
    await wait(() => a.closed);
    assert.equal(a.closed, 'http 410');
    console.log('pair verified: SAS, consent, binary relay, retry, reply, close');
  } finally {
    a.channel.close();
    b.channel.close();
  }
}
main().catch(e => { console.error(e.message.slice(0, 100)); process.exitCode = 1; });
