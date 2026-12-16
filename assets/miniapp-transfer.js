/* A single bounded, explicit file handover per device pair. */
((root) => {
  'use strict';
  const xaips = root.XAIPS || require('./miniapp-xaips.js');
  const LIMIT = 32 * 1024 * 1024, CHUNK = 48 * 1024;
  const validID = id => typeof id === 'string' && /^[A-Za-z0-9_-]{22}$/.test(id);
  const safeName = name => {
    const text = String(name).normalize('NFC').replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069\\/:*?"<>|]/g, '_')
      .replace(/^[. ]+|[. ]+$/g, '').slice(-140);
    if (/^(aux|prn|con|nul|com\d|lpt\d)(\.|$)/i.test(text)) return '_' + text;
    return text || 'Файл';
  };
  class Transfer {
    constructor(send, changed, failed) {
      this.send = send;
      this.changed = changed;
      this.failed = failed;
    }

    update(file, phase) {
      if (this.current !== file) return;
      file.phase = phase;
      this.changed(file);
    }

    async offer(blob) {
      if (this.current || !blob || !Number.isSafeInteger(blob.size) || blob.size < 1 || blob.size > LIMIT) {
        throw Error('Выберите один непустой файл до 32 МБ.');
      }
      const file = this.current = {
        id: xaips.encode(crypto.getRandomValues(new Uint8Array(16))),
        sending: true, name: safeName(blob.name), size: blob.size, blob, progress: 0
      };
      this.update(file, 'hashing');
      try {
        file.hash = await xaips.digest(await blob.arrayBuffer());
        if (this.current !== file) return;
        this.update(file, 'waiting');
        await this.send({ type: 'file-offer', id: file.id, name: file.name, size: file.size, hash: file.hash });
      } catch (error) {
        if (this.current === file) this.reset();
        throw error;
      }
    }

    accept() {
      const file = this.current;
      if (file?.phase !== 'offered') return;
      file.buffer = new Uint8Array(file.size);
      this.update(file, 'receiving');
      this.send({ type: 'file-accept', id: file.id }).catch(this.failed);
    }

    cancel() {
      const file = this.current;
      if (file && !['done', 'saved', 'hashing'].includes(file.phase)) {
        this.send({ type: 'file-cancel', id: file.id }).catch(this.failed);
      }
      this.reset();
    }

    reset() {
      this.current = null;
      this.changed(null);
    }

    async write(file) {
      this.update(file, 'sending');
      for (let offset = 0; offset < file.size; offset += CHUNK) {
        if (file !== this.current) return;
        const bytes = await file.blob.slice(offset, offset + CHUNK).arrayBuffer();
        if (file !== this.current) return;
        await this.send({ type: 'file-part', id: file.id, offset, data: xaips.encode(bytes) });
        if (file !== this.current || file.phase !== 'sending') return;
        file.progress = offset + bytes.byteLength;
        this.update(file, file.progress === file.size ? 'checking' : 'sending');
      }
    }

    async receive(msg) {
      if (!validID(msg.id)) throw Error('Некорректный идентификатор файла');
      const { id, name, size, hash } = msg;
      const file = this.current;
      if (msg.type === 'file-offer') {
        if (file || typeof name !== 'string' || name.length > 200 ||
            !Number.isSafeInteger(size) || size < 1 || size > LIMIT ||
            typeof hash !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(hash)) {
          this.send({ type: 'file-cancel', id }).catch(this.failed);
          return;
        }
        this.current = { id, name: safeName(name), size, hash, progress: 0 };
        this.update(this.current, 'offered');
        return;
      }
      if (!file || file.id !== id) return; // already cancelled or replaced
      if (msg.type === 'file-cancel') {
        this.reset();
        return;
      }
      if (msg.type === 'file-accept' && file.phase === 'waiting') {
        this.write(file).catch(this.failed);
        return;
      }
      if (msg.type === 'file-done' && file.sending && file.phase === 'checking' && hash === file.hash) {
        file.blob = null;
        this.update(file, 'done');
        return;
      }
      if (msg.type !== 'file-part' || file.phase !== 'receiving' || msg.offset !== file.progress) {
        throw Error('Порядок передачи файла нарушен');
      }
      const bytes = xaips.decode(msg.data);
      if (bytes.length !== Math.min(CHUNK, file.size - file.progress)) throw Error('Неверный размер части файла');
      file.buffer.set(bytes, file.progress);
      file.progress += bytes.length;
      if (file.progress < file.size) return this.update(file, 'receiving');
      const checksum = await xaips.digest(file.buffer);
      if (this.current !== file) return;
      if (file.hash !== checksum) throw Error('Контрольная сумма файла не совпала. Повторите отправку.');
      file.blob = new Blob([file.buffer], { type: 'application/octet-stream' });
      file.buffer = null;
      this.update(file, 'saved');
      this.send({ type: 'file-done', id, hash: checksum }).catch(this.failed);
    }
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = Transfer;
  else root.XassTransfer = Transfer;
})(globalThis);
