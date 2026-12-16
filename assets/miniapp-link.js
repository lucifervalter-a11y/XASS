(() => {
  'use strict';
  const { api, state, toast } = window.XASS;
  const $ = name => document.getElementById('link' + name);
  let channel, transfer, sharing, timer, download;
  const visible = (name, show) => { $(name).hidden = !show; };
  function notice(message) {
    $('Notice').textContent = message;
    visible('Notice', !!message);
  }
  function busy(flag) {
    $('Again').disabled = $('Connect').disabled = $('Create').disabled = flag;
  }
  async function savedPair(){
    visible('Saved',false);
    if(channel||!state.owner||window.XASS.demo)return;
    try {const key=await XassPair.read();visible('Saved',!!key&&!channel&&state.owner);}
    catch { /* Code-based connection is still available in a private tab. */ }
  }
  function page(name) {
    for (const id of ['Start', 'Wait', 'Live']) visible(id, name === id);
    visible('Leave', name !== 'Start');
  }
  async function request(action, body, signal) {
    const r = await api('link/' + action, {
      method: 'POST', body, signal, keepalive: action === 'leave', timeoutMs: 6500
    });
    if (r.status !== 200 || !r.data) {
      const fallback = r.status === 404 ? 'Обновите сервер XASS для обмена между устройствами.'
        : r.status === 403 ? 'Обмен доступен владельцу XASS.' : 'Сервер обмена недоступен.';
      const detail = r.data?.detail;
      throw Object.assign(Error(r.status !== 404 && typeof detail === 'string' ? detail : fallback),
        { terminal: r.status >= 400 && r.status < 500 && r.status !== 408 });
    }
    return r.data;
  }
  const size = n => n >= 1048576 ? (n / 1048576).toFixed(1) + ' МБ' : Math.ceil(n / 1024) + ' КБ';
  function renderFile(file) {
    if (download) URL.revokeObjectURL(download);
    download = null;
    $('Save').removeAttribute('href');
    $('Save').removeAttribute('download');
    $('Choose').disabled = !!file;
    visible('Transfer', file);
    $('FileName').textContent = file?.name || '';
    if (!file) return;
    const captions = {
      offered: 'Входящий файл', hashing: 'Проверяем файл', waiting: 'Ждём разрешения',
      receiving: 'Получение', sending: 'Отправка', checking: 'Ждём проверки на втором устройстве',
      done: 'Доставлено и проверено', saved: 'Контрольная сумма совпала. Сохраните файл.'
    };
    $('FileNote').textContent = captions[file.phase] + ' · ' + size(file.size);
    $('Progress').value = file.progress / file.size;
    visible('Progress', ['receiving', 'sending', 'checking'].includes(file.phase));
    for (const id of ['Receive', 'Decline']) visible(id, file.phase === 'offered');
    visible('CancelFile', file.phase !== 'offered');
    $('CancelFile').textContent = ['saved', 'done'].includes(file.phase) ? 'Закрыть' : 'Отменить';
    visible('Save', file.phase === 'saved');
    if (file.phase === 'saved') {
      download = URL.createObjectURL(file.blob);
      $('Save').download = file.name;
      $('Save').href = download;
    }
  }
  function renderScreen(stream) {
    visible('Screen', stream);
    visible('RequestScreen', !stream && channel?.canRequestScreen && XassScreen.canWatch);
    visible('Present', !stream && XassScreen.canShare);
    visible('Video', stream?.stream);
    $('Video').srcObject = stream?.stream || null;
    if (!stream) return;
    const text = stream.connected ? (stream.presenter ? 'Вы показываете экран' : 'Экран второго устройства')
      : stream.accepted ? 'Подключение…'
      : stream.presenter ? (stream.stream ? 'Ожидаем зрителя' : 'Выберите окно')
      : 'Вам предлагают посмотреть экран';
    $('StreamStatus').textContent = text;
    const invited = !stream.presenter && !stream.accepted;
    visible('Watch', invited);
    $('Stop').textContent = invited ? 'Отклонить' : 'Остановить';
    if (stream.stream) $('Video').play().catch(() => { $('Video').controls = true; });
  }
  function addText(text, mine) {
    if (!mine) {
      try { window.Telegram?.WebApp?.HapticFeedback?.notificationOccurred('success'); } catch {}
      if(!document.getElementById('view-link').classList.contains('on')) toast('Обмен · Новое сообщение');
      if(document.hidden && 'Notification' in window && Notification.permission==='granted') {
        navigator.serviceWorker?.getRegistration()?.then(reg=>reg?.showNotification('XASS · Обмен',{
          body:'Новое сообщение от подключённого устройства',tag:'xass-link',icon:'/assets/xass-app-icon-180.png'
        })).catch(()=>{});
      }
    }
    const log = $('Log'), item = document.createElement('p');
    item.className = mine ? 'outgoing' : 'incoming';
    item.dir = 'auto';
    item.textContent = text;
    log.append(item);
    while (log.childElementCount > 100) log.firstElementChild.remove();
    log.scrollTop = log.scrollHeight;
  }
  function dismiss(reason) {
    clearInterval(timer);
    sharing?.end(false);
    transfer?.reset();
    sharing = transfer = channel = null;
    $('Log').replaceChildren();
    $('Number').textContent = '';
    $('Code').value = $('Text').value = $('Picker').value = '';
    $('Accept').disabled = false;
    busy(false);
    page('Start');
    notice(reason);
    savedPair();
  }
  function handle(message) {
    if (typeof message?.type !== 'string') throw Error('Некорректное сообщение');
    if (message.type.startsWith('file-')) return transfer.receive(message);
    if (message.type==='screen-request') {
      if(typeof message.id!=='string'||!/^[A-Za-z0-9_-]{22}$/.test(message.id)) throw Error('Неверный запрос показа');
      if(document.hidden||sharing.live||!XassScreen.canShare||!document.getElementById('view-link').classList.contains('on')) {
        channel.send({type:'screen-end',id:message.id}).catch(()=>{});
        if(!XassScreen.canShare)notice('На этом устройстве можно только смотреть. Показ окна доступен с компьютера.');
      } else {
        notice('Второе устройство просит показать экран. Если согласны, нажмите «Показать экран» и выберите окно.');
        $('Present').focus();
      }
      return;
    }
    if(message.type==='screen-invite' && !document.getElementById('view-link').classList.contains('on')){
      channel.send({type:'screen-end',id:message.id}).catch(()=>{});
      return;
    }
    if (message.type==='screen-end'&&!sharing.live)notice('Второе устройство не начало показ.');
    if (message.type.startsWith('screen-')) return sharing.receive(message);
    if (message.type !== 'text' || typeof message.value !== 'string' || message.value.length > 4000) {
      throw Error('Неизвестный тип сообщения');
    }
    addText(message.value, false);
  }

  async function begin(code, remembered=null) {
    if (channel) return;
    if (!state.owner) return notice('Обмен доступен только владельцу XASS.');
    if (window.XASS.demo) return notice('Откройте личный XASS, чтобы связать устройства.');
    notice('');
    busy(true);
    visible('Saved',false);
    const active = channel = new XassChannel(request, {
      code(number, ttl) {
        page('Wait');
        $('WaitTitle').textContent = remembered?'Ждём знакомое устройство':'Код подключения';
        $('Number').textContent = remembered?'':number.slice(0, 5) + ' ' + number.slice(5);
        visible('Accept', false);
        visible('Reject', false);
        const end = Date.now() + ttl * 1000;
        const update = () => {
          const rest = Math.max(0, Math.ceil((end - Date.now()) / 1000));
          $('Instructions').textContent = (remembered?'Нажмите «Подключиться без кода» на втором устройстве · ':'Введите на втором устройстве · ') + Math.floor(rest / 60) +
            ':' + String(rest % 60).padStart(2, '0');
          if (!rest) active.close('Срок кода истёк. Создайте новый.');
        };
        timer = setInterval(update, 500);
        update();
      },
      authenticating(){
        clearInterval(timer);page('Wait');visible('Accept',false);visible('Reject',false);
        $('WaitTitle').textContent='Проверяем устройство';
        $('Number').textContent='';$('Instructions').textContent='Подтверждаем защищённый сеанс…';
      },
      compare(value) {
        clearInterval(timer);
        page('Wait');
        $('WaitTitle').textContent = 'Сверьте цифры';
        $('Number').textContent = value;
        $('Instructions').textContent = 'Нажмите «Цифры совпадают» на обоих устройствах, только если видите одинаковые цифры.';
        visible('Accept', true);
        visible('Reject', true);
      },
      ready() {
        page('Live');
        visible('Remember',!remembered);
        transfer = new XassTransfer(msg => active.send(msg), renderFile, error => active.close(error.message));
        sharing = new XassScreen(msg => active.send(msg), renderScreen, notice);
        renderScreen(null);
        $('CaptureInfo').textContent = 'Файлы до 32 МБ. ' + (XassScreen.canShare
          ? 'Показ окна — по прямому соединению, без звука и управления.'
          : XassScreen.canWatch ? 'На этом устройстве можно смотреть показ с компьютера.'
          : 'Показ экрана не поддерживается этим браузером.');
      },
      message: handle,
      offline(lost) {
        if (lost) sharing?.end(true);
        notice(lost ? 'Связь прервалась. Повторяем подключение…' : '');
      },
      close: dismiss
    });
    try { await active.connect(code,remembered); }
    catch (error) { active.close(error.message || 'Не удалось создать сеанс.'); }
  }

  $('Again').onclick = async()=>{
    try {
      const key=await XassPair.read();
      if(key)await begin(null,key);
      else {savedPair();notice('Пара не найдена. Подключитесь по коду.');}
    }catch(e){notice(e.message);}
  };
  $('Remember').onclick = () => {
    const active=channel;
    window.XASS.ask('Заменить сохранённую пару в этом браузере? Нажмите «Запомнить» и на втором устройстве. Пользуйтесь только на личных устройствах.',async ok=>{
      if(!ok||channel!==active)return;
      try {
        await XassPair.save(active);
        if(channel===active){visible('Remember',false);notice('Сохранено здесь. Нажмите «Запомнить» и на втором устройстве.');}
      }catch(e){notice(e.message);}
    });
  };
  $('Forget').onclick=()=>window.XASS.ask('Удалить сохранённую пару в этом браузере? Для следующего подключения понадобится новый код.',async ok=>{
    if(!ok||channel)return;
    try{await XassPair.forget();visible('Saved',false);notice('Пара удалена.');}catch(e){notice(e.message);}
  });
  $('Create').onclick = () => begin();
  $('Join').onsubmit = event => {
    event.preventDefault();
    const code = $('Code').value.toUpperCase().replace(/[\s-]/g, '');
    if (!/^[2-9A-HJ-NP-Z]{10}$/.test(code)) return notice('Введите все 10 символов кода подключения.');
    begin(code);
  };
  $('Accept').onclick = () => {
    $('Accept').disabled = true;
    $('Instructions').textContent = 'Ждём подтверждения на втором устройстве…';
    const active = channel;
    active.confirm().catch(e => active.close(e.message));
  };
  $('Reject').onclick = () => channel?.close('Цифры различаются. Сеанс отменён.');
  $('Leave').onclick = () => window.XASS.ask('Завершить сеанс? Несохранённые файлы и сообщения исчезнут.',
    ok => { if (ok) channel?.close(); });
  $('Write').onsubmit = async event => {
    event.preventDefault();
    const active = channel;
    const value = $('Text').value.trim();
    if (!active?.ready || !value) return;
    $('Text').value = '';
    try {
      await active.send({ type: 'text', value });
      if (active === channel) addText(value, true);
    } catch (error) {
      if (active === channel) {
        if (!$('Text').value) $('Text').value = value;
        toast(error.message);
      }
    }
  };
  $('Choose').onclick = () => $('Picker').click();
  $('Picker').onchange = () => {
    const file = $('Picker').files[0];
    $('Picker').value = '';
    if (file) transfer?.offer(file).catch(e => toast(e.message));
  };
  $('Receive').onclick = () => transfer?.accept();
  $('Decline').onclick = $('CancelFile').onclick = () => transfer?.cancel();
  $('RequestScreen').onclick=()=>{
    if(!channel?.ready||!channel.canRequestScreen||sharing?.live)return;
    const id=XAIPS.encode(crypto.getRandomValues(new Uint8Array(16)));
    $('RequestScreen').disabled=true;
    setTimeout(()=>{$('RequestScreen').disabled=false;},10000);
    notice('Запрос отправлен. Второе устройство должно выбрать окно.');
    channel.send({type:'screen-request',id}).catch(()=>notice('Не удалось отправить запрос.'));
  };
  $('Present').onclick = () => {notice('');sharing?.present();};
  $('Watch').onclick = () => sharing?.watch();
  $('Stop').onclick = () => sharing?.end();
  addEventListener('pagehide', () => channel?.close());
  document.addEventListener('xass:logout', () => {
    visible('Saved',false);
    sharing?.end();
    channel?.close('Доступ завершён');
    $('Text').value = $('Code').value = '';
    $('Log').replaceChildren();
  });
  document.addEventListener('xass:view', e => {
    if (e.detail.name !== 'link') sharing?.end();
    else savedPair();
  });
  document.addEventListener('xass:boot', () => {
    if (!state.owner) channel?.close('Доступ завершён');
    savedPair();
  });
  if(state.owner)savedPair();
})();
