/* Music artwork, metadata and line presentation. No persistent media cache.
 * The protected JPEG endpoint needs the Telegram header, not a token in a URL. */
((root) => {
  'use strict';
  const plain = value => typeof value === 'string'
    ? value.replace(/<\d{1,3}:\d\d(?:[.:]\d{1,3})?>/g, '').trim().slice(0, 500) : '';
  function parseLyrics(data) {
    const raw = Array.isArray(data?.lines) ? data.lines.slice(0, 2000) : [];
    const lines = raw.map(row => ({
      text: plain(row?.text), start: row?.start, end: row?.end,
      pronunciation: plain(row?.pronunciation || row?.transliteration || row?.romanized_text),
      translation: plain(row?.translation || row?.translated_text)
    })).filter(row => row.text && Number.isFinite(row.start) && Number.isFinite(row.end) &&
      row.start >= 0 && row.end >= row.start && row.end <= 86400).sort((a,b) => a.start-b.start);
    if (data?.synced === true && lines.length) return { lines, synced: true };
    const text = typeof data?.text === 'string' ? data.text.slice(0, 80000).trim() : '';
    return { lines: [], synced: false, text: text || lines.map(row => row.text).join('\n') };
  }
  function currentLine(lines, seconds) {
    if (!lines.length || !Number.isFinite(seconds)) return -1;
    let lo = 0, hi = lines.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (lines[mid].start <= seconds) lo = mid + 1;
      else hi = mid;
    }
    return lo > 0 && seconds < lines[lo-1].end ? lo - 1 : -1;
  }
  function showGap(lines, seconds, phase, index) {
    // Don't leave a breathing indicator behind at the end of the last verse.
    return phase === 'playing' && index === -1 && Number.isFinite(seconds) &&
      seconds >= 0 && seconds < lines[lines.length - 1]?.start;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { parseLyrics, currentLine, showGap };
    return;
  }
  const X = root.XASS;
  if (!X?.music) return;
  const $ = id => document.getElementById(id);
  const state = X.music.state;
  const player = document.querySelector('#xmPlayer .xm-player');
  const art = player.querySelector('.xm-art');
  const mini = $('xmMini').querySelector('img');
  const backup = '/assets/music-note.svg';
  const covers = new Map(), pending = new Map(), queue = new Map();
  let playing = 0, generation = 0, lines = [], active, open = false, expanded = false;
  let suspend = 0, resumeFollow, refresh = 0, retries = 0, lookup;
  const action = (label, fn) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.onclick = fn;
    return button;
  };
  const mode = action('Текст', toggle);
  mode.id = 'xmLyricsButton';
  mode.setAttribute('aria-pressed', 'false');
  player.querySelector('.xm-player-head-actions').prepend(mode);
  const lyrics = document.createElement('section');
  lyrics.id = 'xmLyrics';
  lyrics.hidden = true;
  lyrics.setAttribute('aria-label', 'Текст песни');
  const tools = document.createElement('div'), scroll = document.createElement('div');
  const pauses = document.createElement('span');
  pauses.textContent = '•••';
  pauses.setAttribute('aria-label', 'Музыкальная пауза');
  pauses.className = 'xm-gap';
  const translation = action('Перевод', () => option(translation, 'translation'));
  const pronunciation = action('Произношение', () => option(pronunciation, 'pronunciation'));
  const retry = action('Обновить', () => load(true));
  tools.className = 'xm-lyric-tools';
  tools.append(pronunciation, translation, pauses, retry);
  scroll.className = 'xm-lyric-scroll';
  scroll.tabIndex = 0;
  lyrics.append(scroll, tools);
  player.querySelector('.xm-track-heading').after(lyrics);
  function browse() {
    suspend = Date.now() + 4200;
    clearTimeout(resumeFollow);
    resumeFollow = setTimeout(() => {
      suspend = 0;
      if (open && expanded) follow(active);
    }, 4200);
  }
  for (const event of ['pointerdown', 'wheel', 'touchstart', 'touchmove']) {
    scroll.addEventListener(event, browse, { passive: true });
  }
  function option(button, name) {
    button.setAttribute('aria-pressed', String(lyrics.classList.toggle('show-' + name)));
    follow(active);
  }
  function follow(index) {
    const button = scroll.children[index];
    if (!button || Date.now() < suspend) return;
    const top = button.offsetTop - scroll.clientHeight * 0.3;
    scroll.scrollTo({ top, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
  }
  function progress(seconds) {
    if (!open || !lines.length || !expanded) return;
    const next = currentLine(lines, seconds);
    pauses.hidden = !showGap(lines, seconds, state.state, next);
    if (next === active) return;
    const old = scroll.children[active];
    if (old) old.removeAttribute('aria-current');
    active = next;
    if (next < 0) return;
    scroll.children[next]?.setAttribute('aria-current', 'true');
    follow(next);
  }

  function reset(text) {
    clearTimeout(resumeFollow);
    lines = []; active = undefined; suspend = 0;
    scroll.textContent = text;
    scroll.scrollTop = 0;
    translation.hidden = pronunciation.hidden = pauses.hidden = true;
    clearTimeout(refresh);
  }
  async function load(force = false) {
    const id = playing, serial = ++generation;
    lookup?.abort();
    lookup = new AbortController();
    if (!open || !id || !expanded) return;
    retry.disabled = true;
    reset('Ищем текст…');
    try {
      const url = 'music/tracks/' + id + '/timed-lyrics' + (force ? '?refresh=true' : '');
      const r = await X.api(url, { signal: lookup.signal, timeoutMs: 26000 });
      if (serial !== generation || id !== playing) return;
      if (!r.data?.ok || !r.data.lyrics) throw Error();
      const source = r.data.lyrics;
      const result = parseLyrics(source);
      if (result.synced) {
        lines = result.lines;
        const fragment = document.createDocumentFragment();
        for (const row of lines) {
          const button = action(row.text, () => {
            clearTimeout(resumeFollow);
            suspend = 0;
            X.music.seek(row.start).then(() => follow(active)).catch(e => X.toast(e.message));
          });
          for (const name of ['pronunciation', 'translation']) {
            if (!row[name]) continue;
            const sub = document.createElement('span');
            sub.className = 'xm-' + name;
            sub.textContent = row[name];
            button.append(sub);
          }
          fragment.append(button);
        }
        scroll.replaceChildren(fragment);
        translation.hidden = !lines.some(row => row.translation);
        pronunciation.hidden = !lines.some(row => row.pronunciation);
        progress(state.position);
      } else {
        scroll.textContent = result.text || (source.status === 'instrumental' ? 'Инструментальная запись' :
          source.transcription_pending ? 'Ждём расшифровку с ПК…' : 'Текст пока не найден.');
        if (source.transcription_pending && ++retries <= 5) refresh = setTimeout(() => load(), 30000);
      }
    } catch {
      if (serial === generation) reset('Не удалось получить текст. Проверьте связь и попробуйте ещё раз.');
    } finally {
      if (serial === generation) retry.disabled = false;
    }
  }
  function toggle() {
    open = !open;
    mode.setAttribute('aria-pressed', String(open));
    player.classList.toggle('xm-reading', open);
    lyrics.hidden = !open;
    if (open) { retries = 0; load(); }
    else { generation++; lookup?.abort(); reset(''); }
  }
  function applyCover(id, url) {
    if (playing === id) {
      art.src = mini.src = url || backup;
      if (url) player.style.setProperty('--xm-image', 'url("' + url + '")');
      else player.style.removeProperty('--xm-image');
      X.music.setMediaSession();
    }
    for (const element of document.querySelectorAll('img[data-xm-cover="' + id + '"]')) {
      element.src = url || backup;
    }
  }
  function drain() {
    while (queue.size && pending.size < 3) {
      const id = queue.has(playing) ? playing : queue.keys().next().value;
      queue.delete(id);
      const controller = new AbortController();
      pending.set(id, controller);
      fetchCover(id, controller).finally(() => {
        if (pending.get(id) === controller) pending.delete(id);
        drain();
      });
    }
  }
  async function fetchCover(id, controller) {
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const url = '/proxy.php?_binary=1&_p=' + encodeURIComponent('/api/mini/music/tracks/' + id + '/artwork');
      const headers = { Accept: 'image/jpeg' };
      if (X.initData) headers['X-Telegram-Init-Data'] = X.initData;
      const response = await fetch(url, { signal: controller.signal, credentials: 'same-origin',
        cache: 'no-store', redirect: 'error', headers });
      if (controller.signal.aborted || !state.enabled) return;
      if (response.status === 404) {
        covers.set(id, { expires: Date.now()+60000 });
      } else {
        if (!response.ok || response.headers.get('content-type')?.split(';')[0] !== 'image/jpeg' ||
            Number(response.headers.get('content-length')) > 1048576) return;
        const blob = await response.blob();
        if (!state.enabled || controller.signal.aborted || !blob.size || blob.size > 1048576) return;
        const object = URL.createObjectURL(blob);
        covers.set(id, { url: object });
        applyCover(id, object);
      }
      while (covers.size > 72) {
        const oldest = [...covers.keys()].find(item => item !== playing);
        const record = covers.get(oldest);
        if (record?.url) URL.revokeObjectURL(record.url);
        covers.delete(oldest);
      }
    } catch { /* Optional metadata must not interrupt playback. */ }
    finally { clearTimeout(timer); }
  }
  function want(id, element) {
    if (!Number.isSafeInteger(id) || id <= 0 || !state.enabled || X.demo) return;
    const hit = covers.get(id);
    if (hit?.url) {
      if (element) element.src = hit.url;
      else applyCover(id, hit.url);
      return;
    }
    if (hit?.expires > Date.now() || pending.has(id)) return;
    queue.set(id, true);
    drain();
  }
  const observer = 'IntersectionObserver' in root ? new IntersectionObserver(items => {
    for (const row of items) {
      if (row.isIntersecting) want(Number(row.target.dataset.xmCover), row.target);
    }
  }, { rootMargin: '100px' }) : null;
  function list() {
    observer?.disconnect();
    for (const img of document.querySelectorAll('#xmTracks [data-xm-cover]')) {
      if (observer) observer.observe(img);
      else want(Number(img.dataset.xmCover), img);
    }
  }
  function current(track) {
    if (playing === track.id) return;
    playing = track.id;
    generation++;
    lookup?.abort();
    reset('');
    retries = 0;
    applyCover(playing, null);
    want(playing);
    if (open && expanded) load();
  }
  function invalidate(id) {
    pending.get(id)?.abort();pending.delete(id);
    queue.delete(id);
    const old=covers.get(id);
    if(old?.url)URL.revokeObjectURL(old.url);
    covers.delete(id);
    if(playing===id){
      generation++;lookup?.abort();reset('');retries=0;
      applyCover(id,null);want(id);
      if(open&&expanded)load();
    }
  }
  function mediaArtwork(id) {
    const url = covers.get(id)?.url;
    return url ? [{ src: url, type: 'image/jpeg' }] : [{ src: new URL('/assets/xass-app-icon-512.png', location.origin).href,
      sizes: '512x512', type: 'image/png' }];
  }
  function cleanup() {
    generation++;
    lookup?.abort();
    reset('');
    observer?.disconnect();
    queue.clear();
    pending.forEach(task => task.abort());
    pending.clear();
    covers.forEach(record => { if (record.url) URL.revokeObjectURL(record.url); });
    covers.clear(); playing = 0;
    player.style.removeProperty('--xm-image');
    mini.src = art.src = backup;
    if ('mediaSession' in navigator) navigator.mediaSession.metadata = null;
  }
  for (const id of ['logoutBtn', 'logoutAllBtn']) $(id)?.addEventListener('click', cleanup);
  root.addEventListener('pagehide', cleanup);
  root.addEventListener('pageshow', () => { if (state.current && state.enabled) current(state.current); list(); });
  X.presentation = { list, player: current, progress, mediaArtwork, invalidate, expanded(value) {
    expanded = value;
    if (!value) {
      generation++; lookup?.abort(); clearTimeout(refresh);
    } else if (open) load();
  }};
  list();
})(globalThis);
