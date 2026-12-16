/* A single writer per direction. Retries reuse ciphertext, not the nonce. */
((root) => {
  'use strict';
  const cryptoBox = root.XAIPS || require('./miniapp-xaips.js');
  class Channel {
    constructor(request, events) {
      this.request = request;
      this.events = events;
      this.queue = [];
      this.cursor = 0;
      this.ack = 0;
      this.failures = 0;
      this.controller = new AbortController();
    }

    async connect(room, remembered=null) {
      if (this.started || this.closed) throw Error('Соединение уже создано');
      if (room && remembered) throw Error('Выберите один способ подключения');
      this.remembered = remembered;
      this.started = true;
      this.creator = !room;
      this.identity = await cryptoBox.identity();
      if (this.closed) return;
      const request = { key: this.identity.key };
      if (room) request.room = room;
      if(remembered) request.hint=await cryptoBox.rendezvous(remembered);
      const res = await this.request(remembered ? 'rendezvous' : room ? 'join' : 'create', request, this.controller.signal);
      if (this.closed) return;
      this.auth = { room: res.room, ticket: res.ticket };
      if(remembered) this.creator=!res.key;
      if (room || res.key) await this.pair(res.key);
      else this.events.code(res.room, res.ttl);
      this.wake();
    }

    async pair(key) {
      if (!key || this.closed) return;
      if (this.remoteKey && this.remoteKey !== key) throw Error('Удалённое устройство изменилось.');
      if (this.session) return;
      const session = await this.identity.pairWith(this.auth.room, key, this.creator);
      if (this.closed) return session.close();
      this.identity = null;
      this.session = session;
      this.remoteKey = key;
      if(this.remembered) {
        this.events.authenticating?.();
        // Never block the receive loop waiting for its own outbound ACK.
        this.confirm().catch(e=>this.close(e.message));
      } else this.events.compare(session.verification);
    }

    async confirm() {
      if (this.localVerified || !this.session || this.closed) return;
      this.localVerified = true;
      const message={type:'verified',screen:'rtc1'};
      if(this.remembered) message.proof=await this.session.prove(this.remembered);
      if(this.closed)return;
      await this.enqueue(message);
      this.localAccepted = true;
      this.checkReady();
    }

    checkReady() {
      if (!this.closed && this.localAccepted && this.remoteVerified && !this.ready) {
        this.ready = true;
        this.events.ready();
      }
    }

    send(message) {
      if (!this.ready || !message || message.type === 'verified') {
        return Promise.reject(Error('Сверьте оба кода перед отправкой.'));
      }
      return this.enqueue(message);
    }

    enqueue(message) {
      return new Promise((resolve, reject) => {
        if (this.closed || !this.session) return reject(Error('Сеанс завершён'));
        if (this.queue.length >= 12) return reject(Error('Дождитесь отправки предыдущих пакетов.'));
        this.queue.push({ message, resolve, reject });
        this.wake();
      });
    }

    wake(wait = 0) {
      if (this.closed || this.busy) return;
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.tick(), wait);
    }

    async tick() {
      if (this.closed || this.busy) return;
      this.busy = true;
      let delay = 800;
      try {
        const head = this.queue[0];
        if (head && !head.packet) {
          head.packet = await this.session.seal(head.message);
          head.message = null;
        }
        if (this.closed) return;
        const body = { ...this.auth, cursor: this.cursor, ...head?.packet };
        let response;
        try {
          response = await this.request('exchange', body, this.controller.signal);
        } catch (error) {
          if (this.closed) return;
          if (error.terminal || ++this.failures > 6) throw error;
          this.events.offline(true);
          delay = Math.min(8000, 500 * (2 ** this.failures));
          return;
        }
        if (this.closed) return;
        if (this.failures) this.events.offline(false);
        this.failures = 0;
        await this.pair(response.key);
        if (this.closed) return;
        if (!Array.isArray(response.packets) || response.packets.length > 4 ||
            (response.ack !== this.ack && response.ack !== head?.packet.seq)) {
          throw Error('Неверное подтверждение пакета');
        }
        if (head && response.ack === head.packet.seq) {
          this.ack = response.ack;
          this.queue.shift();
          head.resolve();
        }
        for (const packet of response.packets) {
          const message = await this.session.open(packet);
          if (this.closed) return;
          this.cursor = packet.seq;
          if (message?.type === 'verified' && !this.remoteVerified) {
            if (this.remembered ? !await this.session.authentic(this.remembered,message.proof) :
                Object.hasOwn(message,'proof')) throw Error('Устройство не подтверждено. Повторите привязку по новому коду.');
            if (this.closed) return;
            this.canRequestScreen = message.screen === 'rtc1';
            this.remoteVerified = true;
            this.checkReady();
          } else if (this.ready) {
            // Message handlers must never await this.send() in the read loop.
            await this.events.message(message);
          } else {
            throw Error('Получены данные до подтверждения кодов');
          }
        }
        if (response.packets.length || (this.queue.length && !head)) delay = 0;
        else if (this.queue.length) delay = head?.packet.seq === this.ack ? 0 : 150;
        else delay = this.ready ? 550 : 1100;
      } catch (error) {
        this.close(error.message || 'Не удалось проверить пакет');
      } finally {
        this.busy = false;
        this.wake(delay);
      }
    }

    close(reason = 'Связь завершена') {
      if (this.closed) return;
      this.closed = true;
      this.ready = false;
      clearTimeout(this.timer);
      this.controller.abort();
      this.session?.close();
      this.session = this.identity = this.remembered = null;
      this.queue.splice(0).forEach(item => item.reject(Error(reason)));
      if (this.auth) this.request('leave', this.auth).catch(() => {});
      this.auth = null;
      this.events.close(reason);
    }
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = Channel;
  else root.XassChannel = Channel;
})(globalThis);
