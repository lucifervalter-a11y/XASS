(() => {
  'use strict';
  const X = window.XASS;
  const $ = id => document.getElementById('model' + id);
  const providers = ['ollama', 'hermes'];
  let entries = [], current = 'ollama', selected = '', running = false, loaded = false;
  const histories = new Map();
  const room = () => current + ':' + selected;
  const history = () => histories.get(room()) || [];

  function notice(msg) {
    $('Notice').hidden = !msg;
    $('Notice').textContent = msg;
  }
  function lock(value) {
    running = value;
    for (const id of ['Reload', 'Send', 'List', 'Clear', 'Text', '-ollama', '-hermes']) {
      $(id).disabled = value;
    }
    $('Write').setAttribute('aria-busy', String(value));
  }
  function render() {
    const log = $('Log');
    log.replaceChildren();
    for (const item of history()) {
      const p = document.createElement('p');
      p.className = item.role === 'user' ? 'outgoing' : 'incoming';
      p.dir = 'auto';
      p.textContent = item.content;
      log.append(p);
    }
    log.scrollTop = log.scrollHeight;
  }
  function choose(id) {
    const changed = current !== id;
    current = id;
    const provider = entries.find(p => p.id === current);
    for (const item of providers) $('-' + item).setAttribute('aria-pressed', String(current === item));
    const choices = provider?.models || [];
    $('List').replaceChildren(...choices.map(x => new Option(x, x)));
    if (changed || !choices.includes(selected)) {
      selected = choices[0] || '';
      $('Text').value = '';
    }
    $('List').value = selected;
    $('Chat').hidden = !selected;
    $('Help').hidden = !!selected;
    $('Guide').textContent = current === 'ollama'
      ? 'На узле XASS запустите Ollama с установленной моделью. В настройках сервера включите XASS_OLLAMA_ENABLED и перезапустите XASS.'
      : 'Используйте отдельный Hermes API Server для чата без инструментов. На сервере задайте XASS_HERMES_CHAT_KEY и XASS_HERMES_CHAT_ENABLED. Не отправляйте ключ в переписку.';
    $('Privacy').textContent = (current === 'ollama'
      ? 'Запрос получит Ollama на узле XASS.'
      : 'Запрос получит Hermes. Настроенный в нём провайдер может быть внешним.') +
      ' Контекст: до пяти предыдущих ответов этой модели. История вкладки очищается при выходе.';
    render();
  }
  async function load() {
    if (running) return;
    const generation = epoch;
    lock(true);
    notice('');
    entries = [];
    for (const id of providers) $('State-' + id).textContent = 'Проверяем доступ…';
    try {
      if (X.demo) throw Error('Для подключения ИИ откройте личный XASS.');
      const r = await X.api('models');
      if (generation !== epoch) return;
      if (r.status !== 200 || !Array.isArray(r.data?.providers)) {
        throw Error(r.status === 403 ? 'Доступно только владельцу XASS.' :
          'Не удалось получить список моделей. Проверьте соединение и версию сервера.');
      }
      entries = r.data.providers;
      loaded = true;
    } catch (error) {
      if (generation === epoch) notice(error.message);
    } finally {
      if (generation !== epoch) return;
      for (const id of providers) {
        const entry = entries.find(p => p.id === id);
        const active = !!entry?.models?.length;
        const tag = $('State-' + id);
        tag.classList.toggle('available', active);
        tag.textContent = active ? 'Доступно: ' + entry.models.length :
          entry?.enabled ? entry.note : entry ? 'Не подключено' : 'Нет связи';
      }
      choose(current);
      lock(false);
    }
  }
  $('Write').onsubmit = async e => {
    e.preventDefault();
    const text = $('Text').value.trim();
    if (!selected || !text || running) return;
    const prompt = { role: 'user', content: text };
    const messages = [...history().slice(-10), prompt];
    while (messages.reduce((n, it) => n + it.content.length, 0) > 24000) messages.splice(0, 2);
    const payload = { provider: current, model: selected, messages };
    const before = history();
    const scope = room();
    const generation = epoch;
    lock(true);
    notice('Подтвердите отправку…');
    try {
      const hashes = await Promise.all(messages.map(async item => {
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(item.content));
        return { role: item.role, sha256: Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('') };
      }));
      const proof = await X.passkeyAction('xass-ai:dialogue', { ...payload, messages: hashes });
      if (generation !== epoch) return;
      histories.set(scope, [...before, prompt]);
      $('Text').value = '';
      render();
      notice('Ожидаем ответ от ' + (current === 'ollama' ? 'Ollama' : 'Hermes') + '…');
      const r = await X.api('models/chat', { method: 'POST', body: payload, timeoutMs: 95000,
        headers: proof ? { 'X-XASS-Action-Proof': proof } : {} });
      if (generation !== epoch) return;
      if (r.status !== 200 || r.data?.provider !== current || r.data?.model !== selected || !r.data?.content) {
        throw Error(typeof r.data?.detail === 'string' ? r.data.detail : 'Не удалось получить ответ от модели.');
      }
      histories.set(scope, [...before, prompt, { role: 'assistant', content: r.data.content }].slice(-60));
      notice('');
    } catch (error) {
      if (generation !== epoch) return;
      histories.set(scope, before);
      $('Text').value = text;
      notice(error.message);
    } finally {
      lock(false);
      render();
    }
  };
  let epoch = 0;
  for (const id of providers) $('-' + id).onclick = () => { notice(''); choose(id); };
  $('Reload').onclick = load;
  $('List').onchange = () => {
    selected = $('List').value;
    $('Text').value = '';
    notice('');
    render();
  };
  $('Clear').onclick = () => {
    histories.delete(room());
    $('Text').value = '';
    notice('');
    render();
  };
  function clear() {
    epoch++;
    histories.clear();
    entries = [];
    selected = '';
    $('List').replaceChildren();
    $('Chat').hidden = true;
    lock(false);
    $('Text').value = '';
    render();
    notice('');
    loaded = false;
  }
  document.addEventListener('xass:boot', () => { if (!X.state.owner) clear(); });
  document.addEventListener('xass:view', e => {
    if (e.detail.name === 'models' && !loaded) load();
  });
  addEventListener('pagehide', clear);
  document.addEventListener('xass:logout', clear);
  if (document.getElementById('view-models').classList.contains('on')) load();
})();
