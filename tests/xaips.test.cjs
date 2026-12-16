'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const xaips = require('../assets/miniapp-xaips.js');
const room = 'ABCDE23456';
async function pair(second = room) {
  const [a, b] = await Promise.all([xaips.identity(), xaips.identity()]);
  return Promise.all([a.pairWith(room, b.key, true), b.pairWith(second, a.key, false)]);
}

test('XAIPS/1: matching SAS, encrypted UTF-8 data, independent directions', async () => {
  const [a, b] = await pair();
  assert.match(a.verification, /^\d{4} \d{4}$/);
  assert.equal(a.verification, b.verification);
  const msg = { type: 'text', value: 'Синхронно 🎧' };
  const [x, y] = await Promise.all([a.seal(msg), b.seal(msg)]);
  assert.notEqual(x.box, y.box);
  assert.equal(x.seq, 1);
  assert.doesNotMatch(JSON.stringify(x), /Синхронно/);
  assert.deepEqual(await a.open(y), msg);
  assert.deepEqual(await b.open(x), msg);
  await assert.rejects(b.open(x));
  a.close();
  await assert.rejects(a.seal(msg));
});

test('remembered devices prove fresh directional identity, no export, reflection or reuse', async () => {
  const [a,b]=await pair();
  const [x,y]=await Promise.all([a.localPair(),b.localPair()]);
  assert.equal(x.extractable,false);
  await assert.rejects(crypto.subtle.exportKey('raw',x));
  assert.equal(await xaips.rendezvous(x),await xaips.rendezvous(y));
  const proof=await a.prove(x);
  assert.equal(await b.authentic(y,proof),true);
  assert.equal(await a.authentic(x,proof),false);
  const [c,d]=await pair();
  assert.equal(await d.authentic(y,proof),false);
  assert.equal(await c.authentic(x,await d.prove(y)),true);
  assert.equal(await c.authentic(await c.localPair(),await d.prove(y)),false);
});

test('tampering, reflection, out-of-order and concurrent replay never accepted', async () => {
  const [a, b] = await pair();
  const [x, y] = await Promise.all([a.seal(1), a.seal(2)]);
  await assert.rejects(a.open(x));
  await assert.rejects(b.open(y));
  await assert.rejects(b.open({ seq: 1, box: y.box }));
  const bytes = xaips.decode(x.box);
  bytes[0] ^= 0x10;
  await assert.rejects(b.open({ seq: 1, box: xaips.encode(bytes) }));
  const received = await Promise.allSettled([b.open(x), b.open(x)]);
  assert.deepEqual(received.map(x => x.status), ['fulfilled', 'rejected']);
  assert.equal(await b.open(y), 2);
});

test('session and identity cannot be reused or cross rooms', async () => {
  const [a, b] = await pair('ABCDE23457');
  await assert.rejects(a.open(await b.seal(true)));
  const i = await xaips.identity();
  const j = await xaips.identity();
  await assert.rejects(i.pairWith(room, i.key, true));
  await i.pairWith(room, j.key, true);
  await assert.rejects(i.pairWith(room, j.key, true));
});

test('complete binary chunk with hash fits the relay, rejected oversize does not skip seq', async () => {
  const [a, b] = await pair();
  const bytes = crypto.getRandomValues(new Uint8Array(48 * 1024));
  await assert.rejects(a.seal('x'.repeat(80000)));
  const packet = await a.seal({ blob: xaips.encode(bytes) });
  assert.ok(packet.box.length <= 96 * 1024);
  const received = xaips.decode((await b.open(packet)).blob);
  assert.equal(await xaips.digest(bytes), await xaips.digest(received));
});
