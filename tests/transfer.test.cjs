'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const Transfer = require('../assets/miniapp-transfer.js');
const xaips = require('../assets/miniapp-xaips.js');
const settled = () => new Promise(resolve => setImmediate(resolve));
function setup() {
  const queue = [], errors = [];
  const sender = new Transfer(async m => { queue.push([receiver, m]); }, () => {}, e => errors.push(e));
  const receiver = new Transfer(async m => { queue.push([sender, m]); }, () => {}, e => errors.push(e));
  async function pump() {
    for (let i = 0; i < 80; i++) {
      await settled();
      while (queue.length) {
        const [peer, msg] = queue.shift();
        await peer.receive(msg);
      }
      if (sender.current?.phase !== 'sending' && !queue.length) break;
    }
    assert.deepEqual(errors, []);
  }
  return {sender, receiver, pump, queue};
}

test('file stays on sender until consent, checksum and bytes match after multi-chunk transfer', async () => {
  const { sender, receiver, pump } = setup();
  const input = new File([new Uint8Array(105123).fill(71)], '../music\u202e:fn.txt');
  await sender.offer(input);
  await pump();
  assert.equal(sender.current.phase, 'waiting');
  assert.equal(receiver.current.phase, 'offered');
  assert.equal(receiver.current.buffer, undefined);
  receiver.accept();
  await pump();
  assert.equal(receiver.current.phase, 'saved');
  assert.equal(sender.current.phase, 'done');
  assert.equal(receiver.current.name, '_music__fn.txt');
  assert.deepEqual(await receiver.current.blob.arrayBuffer(), await input.arrayBuffer());
  assert.equal(receiver.current.blob.type, 'application/octet-stream');
});

test('reject too large or empty; decline releases both parties', async () => {
  const { sender, receiver, pump } = setup();
  await assert.rejects(sender.offer({size: 33554433}));
  await assert.rejects(sender.offer({size: 0}));
  await sender.offer(new File(['hello'], 'test.txt'));
  await pump();
  receiver.cancel();
  await pump();
  assert.equal(sender.current, null);
  assert.equal(receiver.current, null);
});

test('hash failure does not expose a download; chunk requires consent', async () => {
  const { sender, receiver, pump } = setup();
  await sender.offer(new File(['abc'], 'small.txt'));
  await pump();
  const part = { id: receiver.current.id, type: 'file-part', data: xaips.encode([1, 2, 3]), offset: 0 };
  await assert.rejects(receiver.receive(part), /Порядок/);
  receiver.accept();
  await assert.rejects(receiver.receive(part), /сумма/);
  assert.equal(receiver.current.blob, undefined);
});
