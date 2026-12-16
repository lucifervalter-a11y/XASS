/* Consent-only, one-way display sharing. No camera, microphone, input,
 * third-party ICE servers, Recording API or automatic reconnect. */
((root) => {
  'use strict';
  class ScreenShare {
    constructor(send, changed, report) {
      this.send = send;
      this.changed = changed;
      this.report = report;
    }

    static get canWatch() {
      return typeof root.RTCPeerConnection === 'function';
    }

    static get canShare() {
      return this.canWatch && typeof root.navigator.mediaDevices?.getDisplayMedia === 'function';
    }

    prompt(id, presenter) {
      const state = this.live = { id, presenter };
      state.deadline = setTimeout(() => {
        if (state === this.live) this.end(true, 'Время подключения истекло. Попробуйте в одной сети Wi-Fi.');
      }, 45000);
      this.changed(state);
      return state;
    }

    async present() {
      if (this.live || !ScreenShare.canShare) return;
      const state = this.prompt(root.XAIPS.encode(crypto.getRandomValues(new Uint8Array(16))), true);
      try {
        const stream = await root.navigator.mediaDevices.getDisplayMedia({
          video: { frameRate: { ideal: 20, max: 30 }, width: { ideal: 1440 } }, audio: false
        });
        if (this.live !== state) {
          stream.getTracks().forEach(t => t.stop());
          return;
        }
        state.stream = stream;
        const video = stream.getVideoTracks()[0];
        if (!video || video.readyState !== 'live') throw Error('Нет видеодорожки');
        video.onended = () => { if (state === this.live) this.end(); };
        this.changed(state);
        await this.send({ type: 'screen-invite', id: state.id });
      } catch {
        if (state === this.live) this.end(false, 'Показ не начат. Выберите окно и разрешите его показ.');
      }
    }

    watch() {
      const state = this.live;
      if (!state || state.presenter || state.accepted) return;
      state.accepted = true;
      this.changed(state);
      this.send({ type: 'screen-watch', id: state.id }).catch(() => {
        if (this.live === state) this.end(false, 'Не удалось ответить на приглашение');
      });
    }

    async negotiate(state, offer) {
      const pc = state.pc = new root.RTCPeerConnection({ iceServers: [] });
      pc.onconnectionstatechange = () => {
        if (this.live !== state) return;
        if (pc.connectionState === 'connected') {
          state.connected = true;
          clearTimeout(state.deadline);
          this.changed(state);
        }
        if (['failed', 'closed', 'disconnected'].includes(pc.connectionState)) {
          this.end(true, 'Прямое соединение прервано. Показ остановлен.');
        }
      };
      if (state.presenter) {
        pc.addTransceiver(state.stream.getVideoTracks()[0], { direction: 'sendonly', streams: [state.stream] });
      } else {
        pc.ontrack = e => {
          if (this.live === state && e.track.kind === 'video') {
            state.stream = new MediaStream([e.track]);
            this.changed(state);
          }
        };
        await pc.setRemoteDescription({ type: 'offer', sdp: offer });
        for (const t of pc.getTransceivers()) t.direction = 'recvonly';
      }
      if (state !== this.live) return;
      await pc.setLocalDescription(state.presenter ? await pc.createOffer() : await pc.createAnswer());
      if (pc.iceGatheringState !== 'complete') {
        await new Promise(resolve => {
          const timer = setTimeout(resolve, 3500);
          pc.onicegatheringstatechange = () => {
            if (pc.iceGatheringState === 'complete') {
              clearTimeout(timer);
              resolve();
            }
          };
        });
      }
      if (state !== this.live) return;
      const sdp = pc.localDescription.sdp;
      if (!sdp.includes('a=candidate:')) throw Error('Нет прямого маршрута');
      await this.send({ type: state.presenter ? 'screen-offer' : 'screen-answer', id: state.id, sdp });
    }

    receive(msg) {
      const { id, type, sdp } = msg;
      if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{22}$/.test(id)) throw Error('Ошибка приглашения');
      const state = this.live;
      if (type === 'screen-invite') {
        if (state || !ScreenShare.canWatch || root.document.hidden) {
          this.send({ type: 'screen-end', id }).catch(() => {});
        } else {
          this.prompt(id, false);
        }
        return;
      }
      if (!state || id !== state.id) return;
      const fail = () => {
        if (this.live === state) this.end(true, 'Нет прямого видеосоединения. Проверьте общую сеть Wi-Fi.');
      };
      if (type === 'screen-end') return this.end(false, 'Другое устройство завершило показ.');
      if (type === 'screen-watch' && state.presenter && state.stream && !state.pc) {
        state.accepted = true;
        this.changed(state);
        this.negotiate(state).catch(fail);
        return;
      }
      if (!state.accepted || typeof sdp !== 'string' || sdp.length > 24000 ||
          (sdp.match(/^m=/gm) || []).length !== 1 || !/^m=video /m.test(sdp)) return fail();
      if (type === 'screen-offer' && !state.presenter && !state.pc) {
        this.negotiate(state, sdp).catch(fail);
      } else if (type === 'screen-answer' && state.presenter && state.pc?.signalingState === 'have-local-offer') {
        state.pc.setRemoteDescription({ type: 'answer', sdp }).catch(fail);
      } else fail();
    }

    end(notify = true, note = '') {
      const state = this.live;
      this.live = null;
      if (!state) return;
      clearTimeout(state.deadline);
      state.stream?.getTracks().forEach(t => t.stop());
      state.pc?.close();
      if (notify) this.send({ type: 'screen-end', id: state.id }).catch(() => {});
      this.changed(null);
      if (note) this.report(note);
    }
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = ScreenShare;
  else root.XassScreen = ScreenShare;
})(globalThis);
