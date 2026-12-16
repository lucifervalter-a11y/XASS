(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const X = window.XASS;
  const paths = {
    search: 'M16.8 16.8 21 21M19 11a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z',
    pair: 'M12 17H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h13a2 2 0 0 1 2 2v1M6 20h6m-2-3v3 M16 9h5a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-5a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1zm2 10h1',
    lock: 'M7 10V7a5 5 0 0 1 10 0v3M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zm6 4v3',
    spark: 'M10 4c.9 6.1 2.4 8.1 8 9-5.6.9-7.1 2.9-8 9-.9-6.1-2.4-8.1-8-9 5.6-.9 7.1-2.9 8-9zm8-3v6m-3-3h6m-1 13v4m-2-2h4',
    key: 'M14 4a5.8 5.8 0 1 1-1.6 9.3L10 15.7v2.8H7V21H3v-4l7-7A5.8 5.8 0 0 1 14 4zm2.4 3.4h.1',
    local: 'M7 5h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zm2 4h6v6H9zM2 9h3M2 15h3M19 9h3m-3 6h3M9 2v3m6-3v3M9 19v3m6-3v3',
    archive: 'M4 9v10q0 2 2 2h12q2 0 2-2V9M3 4h18v5H3zm7 9h4',
    folder: 'M2 7q0-2 2-2h5l2 2h9q2 0 2 2v9q0 2-2 2H4q-2 0-2-2zM2 10h20',
    bubble: 'M21 11a9 8 0 0 1-9 8 12 12 0 0 1-4-.7l-4.5 2L5 16a9 8 0 1 1 16-5zM8 10h8m-8 3h5',
    weather: 'M6 12a5 5 0 1 1 9-4m-5-7v1M2 4l1 1m16-1-1 1M2 10h1M7 20a4 4 0 1 1 1.6-7.6A5.5 5.5 0 0 1 19 14a3 3 0 0 1 0 6z',
    music: 'M8 17V6l12-3v12M8 9l12-3M8 17a3 2.6 0 1 1-6 .8A3 2.6 0 0 1 8 17zm12-2a3 2.6 0 1 1-6 .8 3 2.6 0 0 1 6-.8z',
    user: 'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0zM4 20a8 6 0 0 1 16 0z',
    next: 'm9 6 6 6-6 6',
    up: 'M12 20V4m-7 7 7-7 7 7',
    refresh: 'M20 11a8 8 0 1 0-2 6m2-12v6h-6'
  };
  for (const host of document.querySelectorAll('[data-symbol]')) {
    const path = paths[host.dataset.symbol];
    if (!path) continue;
    host.innerHTML = '<svg aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.75" ' +
      'stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><path d="' + path + '"/></svg>';
  }
  const rail = $('tabs');
  rail.setAttribute('aria-label', 'Разделы XASS');
  function activate(name) {
    const active = ['weather', 'site', 'hermes'].includes(name) &&
      matchMedia('(max-width: 899px)').matches ? 'tools' : name;
    for (const button of rail.querySelectorAll('.tab')) {
      button.classList.toggle('on', button.dataset.view === active);
      if (button.dataset.view === active) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
    document.body.dataset.studioView = name;
  }
  const updateView = () => activate(document.querySelector('.view.on')?.id.slice(5) || 'home');
  document.addEventListener('xass:view', e => activate(e.detail.name));
  matchMedia('(max-width: 899px)').addEventListener('change', updateView);
  updateView();
  for (const item of document.querySelectorAll('.studio-links [data-panel],.studio-aux')) {
    item.onclick = () => {
      const go = () => {
        X.showView('tools');
        requestAnimationFrame(() => {
          document.querySelector('[data-cc-panel="' + item.dataset.panel + '"]')?.click();
        });
      };
      if ($('view-site').classList.contains('on') && X.state.profileDirty) {
        X.ask('Перейти без сохранения изменений профиля?', ok => ok && go());
      } else go();
    };
  }
  function track() {
    const name = $('homeTrack').textContent.trim();
    $('studioTrack').textContent = !name || /нет свежих|ничего не|не играет|нет данных|не найден|^не указано$|^—$/i.test(name)
      ? 'Медиатека' : name;
  }
  new MutationObserver(track).observe($('homeTrack'), { childList: true, subtree: true, characterData: true });
  function boot() {
    const user = X.state.boot?.user;
    const name = user?.first_name?.trim() || user?.username || 'Профиль';
    $('studioName').textContent = name;
    $('studioBadge').textContent = Array.from(name)[0]?.toLocaleUpperCase('ru') || 'X';
    $('helloTitle').textContent = name === 'Профиль' ? 'Обзор' : 'Привет, ' + name;
    const time = new Intl.DateTimeFormat('ru', { weekday: 'long', month: 'long', day: 'numeric' });
    document.querySelector('#view-home .intro .eyebrow').textContent = time.format(new Date());
    track();
  }
  const desk = $('nasDesk');
  let serial = 0;
  const synology = () => X.state.owner && X.state.boot?.archive?.mode === 'synology';
  const visible = () => desk?.closest('.cc-panel.active') && $('view-tools').classList.contains('on') && synology();
  const element = (tag, cls, value) => {
    const node=document.createElement(tag);
    node.className=cls;
    if (value!=null) node.textContent=value;
    return node;
  };
  function row(parent, name, value, state='') {
    const line=element('div','nd-row');
    line.append(element('span','',name),element('strong',state,value));
    parent.append(line);
  }
  function displayOverview(data) {
    const {worker:w,personal:p,archive:a,integrations:apps}=data;
    const c=w.counters||{};
    const phases={online:'В сети',catchup:'Синхронизация',retrying:'Переподключение',starting:'Запуск',
      unauthorized:'Токен отклонён',stale:'Нет свежих данных',handler_error:'Ошибка обработки',
      conflict:'Запущена вторая копия',stopped:'Остановлен',rate_limited:'Лимит Telegram',
      waiting_for_telegram:'Ожидание сети'};
    const wrap=element('div','nd-wrap');
    const card=title=>{
      const block=element('div','nd-card');
      block.append(element('h3','',title));
      wrap.append(block);
      return block;
    };
    const tg=card('Telegram');
    row(tg,'Бот',phases[w.state]||'Нет данных',w.available?'nd-ok':'nd-warn');
    row(tg,'Business',p.connected?'Подключён':'Не подключён',p.connected?'nd-ok':'nd-warn');
    if (p.connected && Number.isSafeInteger(c.owner_binding_confirmed)) {
      const verified = c.owner_binding_confirmed === 1;
      row(tg,'Последняя проверка связи',verified ? 'Подтверждена Telegram' :
        c.owner_check_unavailable ? 'Ответ не получен' : 'Не подтверждена',verified ? 'nd-ok' : 'nd-warn');
    }
    row(tg,'Сохранение',p.saving?'Включено':'Приостановлено');
    row(tg,'Уведомления',!p.notify?'По запросу':p.quiet?'Тихие часы':(p.cards?'Карточки':'Сводки')+(p.sound?' · звук':' · тихо'));
    if (Number.isSafeInteger(w.last_ok_seconds)) row(tg,'Последний ответ',w.last_ok_seconds+' с назад');
    if (Number.isSafeInteger(c.archived)) {
      row(tg,'Сохранено в основном аккаунте',Number.isSafeInteger(c.owner_saved)
        ? String(c.owner_saved) : c.archived === 0 ? '0' : 'Нет разбивки по аккаунтам');
    }
    if (c.skip_connection > 0) {
      const causes = [
        ['Без разрешения владельца','ungranted'],['Связь отключена','disabled'],
        ['Telegram отклонил проверку','rejected'],['Данные владельца не совпали','identity'],
        ['Нет идентификатора','invalid_id'],['Нет ответа о подключении','invalid_reply']
      ];
      row(tg,'Пропущено без привязки',String(c.skip_connection),'nd-warn');
      for (const [label,key] of causes) {
        const n=c['skip_connection_'+key];
        if (Number.isSafeInteger(n) && n>0) row(tg,label,String(n));
      }
      tg.append(element('p','nd-note','Здесь показаны все подключения. Личная проверка показывает только ваш архив.'));
    }
    const notifications=element('button','xi-entry','Уведомления об удалениях  ›');
    notifications.type='button';
    notifications.onclick=()=>window.XassInbox?.open('settings');
    tg.append(notifications);
    const info=element('details','nd-info');
    info.append(element('summary','','За этот запуск'));
    const stats=[['Обработано','processed'],['Сохранено','archived'],['Удаления','deleted'],['Правки','edited'],
      ['Карточки','live_cards'],['Сводки','summaries'],['Пропущено','skipped'],['Повторы','skip_duplicate'],
      ['Защищённые','skip_restricted'],['Сбои Telegram','telegram_errors']];
    if (!stats.some(([,k])=>Number.isSafeInteger(c[k]))) info.append(element('p','','Счётчики пока недоступны.'));
    for (const [label,key] of stats) if (Number.isSafeInteger(c[key])) row(info,label,String(c[key]));
    tg.append(info);
    const archive=card('Архив переписки');
    archive.append(element('p','nd-note',Number(a.deleted).toLocaleString('ru')+' удалённых в основном аккаунте'));
    const links=(data.linked||[]).filter(n=>Number.isSafeInteger(n)&&n>0);
    const select=element('select','nd-select');
    select.setAttribute('aria-label','Аккаунты архива');
    for (const [id,label] of [[0,'Основной аккаунт'],...(links.length?[[-1,'Все мои аккаунты']]:[]),
                               ...links.map(id=>[id,'Telegram ID '+id])]) {
      const opt=element('option','',label);
      opt.value=String(id); select.append(opt);
    }
    const actions=element('div','nd-actions');
    for (const [filter,label] of [['delete','Удалённые'],['edit','Правки']]) {
      const action=element('button','btn',label);
      action.type='button';
      action.onclick=()=>window.XASSArchive?.openChanges(Number(select.value),filter);
      actions.append(action);
    }
    const help=element('details','nd-info');
    help.append(element('summary','','Как привязать свой аккаунт'));
    const instructions=element('ol','');
    for (const step of ['В личке с ботом на втором аккаунте отправьте /myid.',
      'С основного отправьте /grant ID, затем /link ID. Вместо ID подставьте число.',
      'На втором аккаунте подключите бота в Telegram Business, включите архив в /settings и подтвердите /link за 10 минут.',
      'Обновите этот экран. Отвязка — /unlink на втором аккаунте или /unlink ID на основном.']) {
      instructions.append(element('li','',step));
    }
    help.append(instructions,element('p','','Общая лента показывает только удаления и правки. Уведомления приходят каждому в его личку.'));
    archive.append(select,actions,help);
    const integrations=card('Подключения');
    row(integrations,'Discord',apps.discord==='http_only'?'Только HTTP':'Не настроен','nd-warn');
    row(integrations,'Hermes',apps.hermes==='configured'?'Задан · нужен тест':'Не подключён');
    row(integrations,'XASS',data.version);
    integrations.append(element('p','nd-note','Установка и откат — в Container Manager на Synology.'));
    desk.replaceChildren(wrap);
  }

  async function loadOverview() {
    if (!desk) return;
    const seq=++serial;
    const nas=synology();
    for (const id of ['serverOperations','serviceList','updateResult']) {
      if($(id)) $(id).classList.toggle('nd-hidden',nas);
    }
    desk.hidden=!visible();
    desk.replaceChildren();
    if (desk.hidden) return;
    desk.append(element('p','nd-note','Получаю состояние сервера…'));
    try {
      const result=await X.api('server/overview');
      if(seq!==serial || !visible()) return;
      if(!result.data?.ok) throw Error();
      displayOverview(result.data);
    } catch {
      if (seq===serial) desk.replaceChildren(element('p','nd-note','Не удалось получить состояние XASS. Обновите данные.'));
    }
  }
  for(const name of ['xass:panel','xass:boot','xass:view']) document.addEventListener(name,loadOverview);
  const clear=()=>{serial++;desk?.replaceChildren();};
  document.addEventListener('xass:logout',clear);
  addEventListener('pagehide',clear);
  addEventListener('pageshow',loadOverview);
  loadOverview();

  if (X.state.boot) boot();
  document.addEventListener('xass:boot', boot);
})();
