/* XAIPS/1: application framing for a two-device session, not a new cipher.
 * The server sees the two ephemeral public keys, packet lengths and timing.
 * Compare the short authentication string in person before accepting. */
((root) => {
  'use strict';
  const enc = new TextEncoder();
  const dec = new TextDecoder('utf-8', { fatal: true });
  const PROTOCOL = 'XASS/XAIPS/1';
  const MAX_PLAIN = 71424;
  const MAX_SEQ = 0xffffffff;

  function encode(input) {
    const bytes = new Uint8Array(input);
    let text = '';
    for (let i = 0; i < bytes.length; i += 8192) {
      text += String.fromCharCode(...bytes.subarray(i, i + 8192));
    }
    return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  function decode(text) {
    if (typeof text !== 'string' || !/^[A-Za-z0-9_-]+$/.test(text)) throw Error('Неверные данные XAIPS');
    const bytes = Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
    if (encode(bytes) !== text) throw Error('Неверная кодировка XAIPS');
    return bytes;
  }
  function iv(sequence) {
    const bytes = new Uint8Array(12);
    new DataView(bytes.buffer).setUint32(8, sequence, false);
    return bytes;
  }
  async function digest(bytes) {
    return encode(await crypto.subtle.digest('SHA-256', bytes));
  }

  async function rendezvous(localKey) {
    return encode(await crypto.subtle.sign('HMAC',localKey,enc.encode(PROTOCOL+'/meeting-v1')));
  }
  async function identity() {
    if (!root.crypto?.subtle) throw Error('Для обмена нужен HTTPS и поддержка Web Crypto.');
    const c = crypto.subtle;
    const curve = { name: 'ECDH', namedCurve: 'P-256' };
    const pair = await c.generateKey(curve, false, ['deriveBits']);
    const key = encode(await c.exportKey('raw', pair.publicKey));
    let paired = false;
    async function pairWith(room, otherKey, creator) {
      if (paired || !/^[2-9A-HJ-NP-Z]{10}$/.test(room) || typeof creator !== 'boolean' ||
          typeof otherKey !== 'string' || otherKey.length !== 87 || otherKey === key) {
        throw Error('Сеанс XAIPS недействителен');
      }
      paired = true;
      const peer = await c.importKey('raw', decode(otherKey), curve, false, []);
      const secret = await c.deriveBits({ name: 'ECDH', public: peer }, pair.privateKey, 256);
      const base = await c.importKey('raw', secret, 'HKDF', false, ['deriveKey', 'deriveBits']);
      new Uint8Array(secret).fill(0);
      const keys = creator ? [key, otherKey] : [otherKey, key];
      const transcript = [PROTOCOL, room, ...keys].join('|');
      const salt = await c.digest('SHA-256', enc.encode(transcript));
      const hkdf = label => ({ name: 'HKDF', hash: 'SHA-256', salt, info: enc.encode(PROTOCOL + '/' + label) });
      const direction = creator ? 'A>B' : 'B>A';
      const reverse = creator ? 'B>A' : 'A>B';
      const transform = (d, usage) => c.deriveKey(hkdf('data/' + d), base,
        { name: 'AES-GCM', length: 256 }, false, [usage]);
      const [sendKey, receiveKey, sas] = await Promise.all([
        transform(direction, 'encrypt'), transform(reverse, 'decrypt'),
        c.deriveBits(hkdf('compare'), base, 32)
      ]);
      const digits = String(new DataView(sas).getUint32(0) % 100000000).padStart(8, '0');
      const verification = digits.slice(0, 4) + ' ' + digits.slice(4);
      const params = (d, n) => ({
        name: 'AES-GCM', iv: iv(n), tagLength: 128,
        additionalData: enc.encode([transcript, d, n].join('|'))
      });
      let written = 0, read = 0, opening = false, closed = false;
      async function seal(message) {
        const body = enc.encode(JSON.stringify(message));
        if (closed || written >= MAX_SEQ || body.length > MAX_PLAIN || !body.length) {
          throw Error('Превышен лимит XAIPS или сеанс закрыт');
        }
        const seq = ++written;
        try {
          return { seq, box: encode(await c.encrypt(params(direction, seq), sendKey, body)) };
        } catch (error) {
          closed = true; // never reuse an IV following a failed operation
          throw error;
        }
      }
      async function open(packet) {
        if (closed || opening || !packet || packet.seq !== read + 1 || packet.seq > MAX_SEQ ||
            typeof packet.box !== 'string' || packet.box.length > 98304) {
          throw Error('Нарушена последовательность пакетов XAIPS');
        }
        opening = true;
        try {
          const bytes = await c.decrypt(params(reverse, packet.seq), receiveKey, decode(packet.box));
          const message = JSON.parse(dec.decode(bytes));
          read++;
          return message;
        } finally {
          opening = false;
        }
      }
      function localPair() {
        if (closed) throw Error('Связь завершена');
        return c.deriveKey(hkdf('local-pair-v1'),base,
          {name:'HMAC',hash:'SHA-256',length:256},false,['sign','verify']);
      }
      const evidence = d => enc.encode(transcript+'|resume-v1|'+d);
      async function prove(localKey) {
        if (closed) throw Error('Связь завершена');
        return encode(await c.sign('HMAC',localKey,evidence(direction)));
      }
      async function authentic(localKey,proof) {
        return !closed && typeof proof==='string' && proof.length===43 &&
          await c.verify('HMAC',localKey,decode(proof),evidence(reverse));
      }
      return Object.freeze({ verification, seal, open, localPair, prove, authentic, close() { closed = true; } });
    }
    return Object.freeze({ key, pairWith });
  }

  const api = Object.freeze({ identity, encode, decode, digest, rendezvous });
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.XAIPS = api;
})(globalThis);
