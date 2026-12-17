/* XASS inbox. Personal responses and attachments live only in this view. */
(() => {
  'use strict';
  const root = document.getElementById('personalInbox');
  if (!root) return;
  const X = () => window.XASS;
  const E = (tag, cls, label) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (label != null) n.textContent = label;
    return n;
  };
  const button = (label, action, cls='') => {
    const b = E('button',cls,label);
    b.type = 'button'; b.onclick = action; return b;
  };
  const date = n => n ? new Date(n*1000).toLocaleString('ru-RU', {
    day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'
  }) : 'Нет событий';
  const phases = {online:'На связи', catchup:'Синхронизация', conflict:'Запущено два бота',
    retrying:'Переподключение', stale:'Нет свежих данных', stopped:'Остановлен',
    unauthorized:'Ошибка авторизации', waiting_for_telegram:'Ожидание Telegram',
    starting:'Запуск', rate_limited:'Лимит Telegram', handler_error:'Ошибка обработки'};
  const outcomes = {
    queued:'В очереди', sending:'Отправляем запрос…', expired:'Время ожидания истекло',
    sent:'Telegram принял карточку', silent:'Telegram принял карточку без звука',
    refused:'Telegram отклонил сообщение. Откройте бота и нажмите «Запустить».',
    unknown:'Ответ не получен. Во избежание дубля бот не отправит сообщение повторно.',
    cancelled:'Запрос отменён', limited:'Telegram попросил подождать',
    missing:'Нет привязки', confirmed:'Привязка подтверждена Telegram',
    unconfirmed:'Telegram не подтвердил привязку', unavailable:'Проверка временно недоступна'
  };
  const modes={SAVE_FULL:'Текст и файлы',SAVE_BASIC:'Текст',SAVE_PRIVATE_ONLY:'Личные чаты'};
  const requests={test:'Тест',replay:'Повтор',binding:'Привязка'};
  // A report is an allowlist, not a redacted status dump. Do not copy raw free
  // text, version IDs, dates, URLs, account data or new backend fields.
  function deliveryReport(st){
    const fixed=(table,key,other)=>typeof key==='string' && Object.hasOwn(table,key)?table[key]:other;
    const age=Number.isInteger(st.lag)&&st.lag>=0
      ?st.lag<15?' <15 с':st.lag<60?' <1 мин':st.lag<180?' <3 мин':' ≥3 мин':'';
    const last=st.last, task=st.request;
    const notices={
      card:'карточка принята',quiet_card:'карточка принята без звука',
      digest:'сводка принята',quiet_digest:'сводка принята без звука',
      refused:'отклонено Telegram', unknown:'не подтверждено', retry:'повтор запланирован',
      disabled:'не назначено',read:'отмечено просмотренным',offered:'без повтора',
      paused:'архив на паузе',manual:'только по запросу',deferred:'ждёт окончания тихих часов',
      pending:'ожидает отправки',chat_muted:'отключено для диалога',disconnected:'прежняя привязка отключена'
    };
    const mode=!st.enabled?'на паузе':fixed(modes,st.mode,'неактивно');
    const notification=!st.digests?'только по запросу':
      (st.cards?'карточки':'сводки')+(st.sound?' со звуком':' без звука');
    const quiet=!st.quiet?'не действуют':st.quiet_silent?'без звука':'отложено';
    const seen=k=>Number.isSafeInteger(st.events?.[k])&&st.events[k]>0?'есть':'нет';
    const rows=[
      'XASS · Доставка Telegram · 0.22',
      'Бот: '+fixed(phases,st.worker,'Нет отчёта')+age,
      'Business: '+(st.connected?'есть привязка':'нет привязки'),
      'Архив: '+mode, 'Уведомления: '+notification, 'Тихие часы: '+quiet,
    ];
    if(st.enabled){
      rows.push('Получено: сообщение — '+seen('create')+', правка — '+seen('edit')+', удаление — '+seen('delete'));
      if(last) rows.push('Последнее удаление: '+fixed(notices,last.category||last.state,'нет данных')+
        (last.has_text?' · с текстом':' · без текста'));
    }
    if(task) rows.push(fixed(requests,task.kind,'Запрос')+': '+fixed(outcomes,task.state,'Нет ответа'));
    return rows.join('\n');
  }
  const objects = new Set();
  let dialogFilter='',dialogScroll=0,debounce;
  let restricted=false, seq=0, refresh, focus, current, page, chat, deleted=false, busy=false;
  function clear(){
    seq++; clearTimeout(refresh);clearTimeout(debounce);clearTimeout(ticker);
    objects.forEach(url=>URL.revokeObjectURL(url)); objects.clear();
    root.replaceChildren();
  }
  function close(){
    clear(); current=chat=null;dialogFilter='';dialogScroll=0;deleted=false; root.hidden=true;
    document.body.classList.remove('xi-open');
    for (const id of ['app','tabs']) document.getElementById(id).inert=false;
    if (restricted) {
      document.getElementById('gate').style.display='flex';
      document.getElementById('loader').style.display='none';
      document.getElementById('deny').style.display='block';
      document.getElementById('denyText').textContent='Откройте XASS заново из личного чата с ботом.';
    } else focus?.focus({preventScroll:true});
  }
  function issue(msg){
    const status = root.querySelector('.xi-alert');
    if(status){status.hidden=false;status.textContent=msg;status.scrollIntoView({block:'nearest'});}
  }
  async function get(path, options) {
    const r=await X().api('inbox/'+path,options);
    if (r.status===401 || r.status===403) {
      if (!root.hidden) close();
      throw Error('Нет доступа к архиву. Откройте XASS заново из Telegram.');
    }
    if (!r.data?.ok) throw Error(typeof r.data?.detail==='string'?r.data.detail:'Не удалось получить ответ от XASS.');
    return r.data;
  }
  function shell(preserve=true){
    const prev = root.querySelector('.xi-inner')?.scrollTop || 0;
    clear(); root.hidden=false;
    document.body.classList.add('xi-open');
    for (const id of ['app','tabs']) document.getElementById(id).inert=true;
    const frame=E('div','xi-frame'), bar=E('div','xi-bar'), nav=E('div','xi-nav'), main=E('div','xi-inner');
    bar.append(E('strong','',restricted?'Личный архив':'XASS'));
    if(!restricted) bar.append(button('Готово',close));
    for (const [k,v] of [['archive','Сообщения'],['settings','Уведомления']]){
      const b=button(v,()=>{chat=null;open(k);});
      b.setAttribute('aria-pressed',String(page===k));nav.append(b);
    }
    const alert=E('p','xi-alert');alert.role='alert';alert.hidden=true;
    frame.append(bar,nav,alert,main);root.append(frame);
    if(preserve&&prev)requestAnimationFrame(()=>{main.scrollTop=prev;});
    return main;
  }
  async function change(action,question='',kind=false,version=0){
    if (busy || (question && !window.confirm(question))) return;
    busy=true;
    const ticket=seq;
    root.setAttribute('aria-busy','true');
    try{
      const path=kind?'request':'settings';
      const body=kind?{kind:action,version}:{action};
      const token=await X().passkeyAction('inbox:'+path,body);
      if (ticket!==seq) return;
      await get(path,{method:'POST',body,headers:token?{'X-Xass-Action-Proof':token}:{}});
      if(ticket===seq) await update();
    }catch(e){if(ticket===seq) issue(e.message);}
    finally{busy=false;root.removeAttribute('aria-busy');}
  }
  function section(main,title){
    main.append(E('h3','xi-label',title));
    const box=E('div','xi-box');main.append(box);return box;
  }
  function viewSignature(st){
    if(!st)return '';
    // A changing clock must not replace the controls beneath a finger.
    const {lag,request,...data}=st;
    return JSON.stringify({...data,hasLag:Number.isInteger(lag),request:request&&{
      ...request,cooldown:!['queued','sending'].includes(request.state)&&request.cooldown>0
    }});
  }
  const lagText=lag=>lag<5?'Только что':lag+' с назад';
  const cooldownText=t=>t?.cooldown>0&&!['queued','sending'].includes(t.state)?' · Повтор через '+t.cooldown+' с':'';
  function refreshClocks(st){
    const lag=root.querySelector('.xi-lag');
    if(lag&&Number.isInteger(st.lag))lag.textContent=lagText(st.lag);
    const cooldown=root.querySelector('.xi-wait');
    if(cooldown)cooldown.textContent=cooldownText(st.request);
  }
  // Count down locally. Only a fresh server status can unlock an action.
  let ticker;
  function countdown(st){
    clearTimeout(ticker);
    const task=st.request;
    if(!cooldownText(task)||!Number.isSafeInteger(task.cooldown))return;
    const node=root.querySelector('.xi-wait');
    if(!node)return;
    const until=performance.now()+task.cooldown*1000;
    const tick=()=>{
      if(!node.isConnected||document.hidden)return;
      const left=Math.ceil((until-performance.now())/1000);
      node.textContent=left>0?cooldownText({...task,cooldown:left}):' · Проверяем доступность…';
      if(left>0)ticker=setTimeout(tick,1000);
    };
    ticker=setTimeout(tick,1000);
  }
  function field(group,k,v){
    const line=E('div','xi-field');
    line.append(E('span','',k),E('span','xi-value',v));group.append(line);
    return line.lastElementChild;
  }
  const alertText='Карточки будут содержать имя и текст переписки. Их может показать экран блокировки. Включить для вашей лички с XASS?';
  function needsKey(){
    const state=X().state;
    return !restricted && state.pwa && !(state.boot?.passkeys||[]).length;
  }
  function keyHelp(main){
    const info=E('div','xi-key');
    info.append(E('strong','','Подтверждение в браузере'),
      E('p','','Статус доступен сразу. Чтобы менять настройки и отправлять карточки, добавьте ключ входа или откройте мини-приложение из Telegram.'),
      button('Настроить ключ входа',()=>{
        close();
        X().showView('tools');
        document.querySelector('[data-cc-panel="iphone"]')?.click();
        const target=document.getElementById('registerPasskeyBtn');
        if(!target)return;
        // The tools hub scrolls to the top of its panel just after opening it.
        setTimeout(()=>{
          if(!target.getClientRects().length||!root.hidden)return;
          target.focus({preventScroll:true});
          target.scrollIntoView({block:'center',behavior:'instant'});
        },80);
      },'xi-action'));
    main.append(info);
  }
  function toggle(box,name,on,yes,no,question=''){
    const b=button('',()=>change(on?no:yes,on?'':question),'xi-switch');
    b.disabled=needsKey();
    b.append(E('span','',name),E('i'));b.setAttribute('role','switch');
    b.setAttribute('aria-checked',String(on));box.append(b);
  }
  function consent(main,st){
    main.append(E('h2','',st.revoked?'Доступ отозван':'Архив на паузе'),
      E('p','xi-note',st.revoked?'Вы отозвали согласие на сохранение.':
        'XASS может сохранять сообщения, правки и доступные вложения из подключённых личных диалогов на сервере. История хранится до удаления или отзыва согласия. Одноразовые и защищённые вложения не копируются.'));
    if(st.revoked)return;
    if(needsKey()){keyHelp(main);return;}
    main.append(button('Включить сохранение',()=>change('enable',
      'Разрешить сохранение новых сообщений из ваших подключённых личных диалогов на сервере XASS?'),'xi-primary'));
  }
  function reportPanel(main,st,expanded){
    const panel=E('details','xi-report');
    panel.append(E('summary','','Отчёт о доставке'),
      E('p','xi-note','Только настройки и результат проверки. Без текста переписки, имён и ID. Отчёт никуда не отправляется.'));
    const report=deliveryReport(st);
    const preview=E('textarea','xi-report-text');
    preview.readOnly=true;
    preview.spellcheck=false;
    preview.rows=9;
    preview.setAttribute('aria-label','Отчёт о доставке');
    const status=E('p','xi-note');
    status.role='status';
    const copy=button('Скопировать отчёт',async()=>{
      try{
        if(!report || typeof X()?.copyText!=='function' || await X().copyText(report)===false)
          throw Error('Clipboard unavailable');
        status.textContent='Отчёт скопирован';
      }catch{
        if(!panel.isConnected)return;
        preview.value=report;
        preview.focus();preview.select();
        status.textContent='Скопируйте выделенный текст вручную.';
      }
    },'xi-action');
    preview.value=report;
    panel.open=expanded;
    panel.append(preview,copy,status);main.append(panel);
  }
  function settings(st){
    const expanded=!!root.querySelector('.xi-report')?.open;
    const main=shell();
    if(st.enabled){
      main.append(E('h2','','Уведомления'));
      const active=st.digests&&st.cards&&st.sound;
      const preview=E('div','xi-preview');
      preview.append(E('small','','XASS    ·    ПРИМЕР'), E('b','',st.cards?'Удалено  ←  Личный диалог':'Изменения в архиве'),
        E('p','',st.cards?'Текст удалённого сообщения':'1 удаление и 1 правка'));
      main.append(preview);
      if(needsKey())keyHelp(main);
      else if(!active) main.append(button('Включить карточки со звуком',()=>change('restore',alertText),'xi-primary'));
      const panel=section(main,'В личку с ботом');
      toggle(panel,'Удаления и правки',st.digests,st.cards?'cards':'digest','mute',st.cards?alertText:'');
      if(st.digests){
        toggle(panel,'Показывать текст',st.cards,'cards','digest',alertText);
        toggle(panel,'Со звуком',st.sound,'sound','silent');
        toggle(panel,'В тихие часы — без звука',st.quiet_silent,'quiet_silent','quiet_defer');
      }
      main.append(E('p','xi-note',!st.digests?'Сейчас уведомления выключены. Новые события доступны только в архиве.':
        (st.quiet_silent?'В тихие часы бот отправляет без звука. ':'В тихие часы отправка откладывается. ')+
        'После простоя и при массовом удалении придёт одна сводка. Звук зависит и от настроек чата в Telegram.'));
    }else consent(main,st);
    if(st.revoked) return;
    const d=section(main,'Проверка доставки');
    field(d,'Бот',phases[st.worker]||'Нет отчёта');
    if(Number.isInteger(st.lag))field(d,'Ответ Telegram',lagText(st.lag)).classList.add('xi-lag');
    field(d,'Telegram Business',st.connected?'Есть привязка':'Нет привязки');
    if(st.enabled){
      field(d,'Сохранение',modes[st.mode]||'Выключено на сервере');
      field(d,'Тихие часы',st.quiet?'Сейчас действуют':'Не действуют');
      for(const [k,v] of [['create','Сообщение'],['edit','Правка'],['delete','Удаление']]) field(d,v,date(st.events[k]));
    }
    if(st.last?.content)field(d,'Исходник',st.last.content);
    const reason=st.last?'Последнее удаление: '+st.last.reason+'.':st.enabled?'В этом архиве пока нет удалений от Telegram.':'Сохранение на паузе.';
    if(st.quiet&&st.enabled&&st.digests&&!st.quiet_silent){
      main.append(E('p','xi-note','Сейчас карточки отложены. Чтобы получить их сразу без звука, включите «В тихие часы — без звука».'));
    }
    main.append(E('p','xi-note',st.connected?reason:'Проверьте в Telegram: Настройки → Telegram для бизнеса → Чат-боты. Подключите XASS и выберите нужные диалоги.'));
    const check=E('div','xi-box');main.append(check);
    const task=st.request, pending=['queued','sending'].includes(task?.state);
    const add=(text,kind,message='')=>{
      const b=button(text,()=>change(kind,message,true,kind==='replay'?st.last.version:0),'xi-action');
      b.disabled=needsKey()||pending||task?.cooldown>0;check.append(b);
    };
    add('Прислать тестовую карточку','test');
    add('Проверить привязку в Telegram','binding');
    if(st.last?.version) add(st.last.has_text?'Повторить последнее удаление':'Прислать сведения об удалении','replay',
      st.last.has_text?'Отправить одну карточку с текстом последнего удаления в вашу личку с ботом?':
        'Сохранённого текста нет. Отправить в вашу личку с ботом доступные сведения об удалении?');
    if(task){
      const what=requests[task.kind];
      const result=E('p','xi-note',(what||'Запрос')+' · '+date(task.at)+'\n'+(outcomes[task.state]||'Нет ответа'));
      const wait=E('span','xi-wait',cooldownText(task));
      wait.setAttribute('aria-live','off');result.append(wait);
      result.role='status';main.append(result);
    }
    reportPanel(main,st,expanded);
    main.append(button('Обновить состояние',()=>update(),'xi-action'));
    if(st.enabled&&!needsKey()) main.append(button('Приостановить сохранение',()=>change('pause',
      'Новые сообщения и уведомления перестанут поступать. Текущая история сохранится, привязка дополнительных аккаунтов будет сброшена.'),'xi-action xi-danger'));
  }
  async function attachment(node,version){
    const ticket=seq;
    node.disabled=true;
    try{
      const url='/proxy.php?_binary=1&_p='+encodeURIComponent('/api/mini/inbox/media/'+version.file);
      const r=await fetch(url,{headers:X().initData?{'X-Telegram-Init-Data':X().initData}:{},
        credentials:'same-origin',cache:'no-store',redirect:'error'});
      if(ticket!==seq)return;
      if(r.status===401||r.status===403){close();return;}
      if(!r.ok)throw Error('Файл недоступен');
      const blob=await r.blob();
      if(ticket!==seq)return;
      const link=URL.createObjectURL(blob);objects.add(link);
      const tag=({'image/jpeg':'img','audio/ogg':'audio','video/mp4':'video'})[blob.type];
      const view=E(tag||'a','xi-file');
      if(tag){view.controls=true;view.playsInline=true;view.src=link;view.alt='Сохранённое вложение';}
      else {view.href=link;view.download='XASS-вложение';view.textContent='Сохранить файл';}
      node.replaceWith(view);
    }catch{node.disabled=false;node.textContent='Не загружено · Повторить';}
  }
  function archive(st,returning=false){
    const main=shell(false);
    if(!st.enabled){consent(main,st);return;}
    const conversation=chat, ticket=seq;
    if(conversation) root.querySelector('.xi-bar strong').replaceWith(
      button('‹  Все диалоги',()=>{chat=null;archive(st,true);},'xi-back'));
    main.append(E('h2','',conversation?conversation.name:'Сообщения'));
    const controls=E('div','xi-nav xi-filters'), list=E('div','xi-list');
    for(const [name,only] of [['Все',false],['Удалённые',true]]){
      const b=button(name,()=>{if(deleted===only)return;deleted=only;archive(st);});
      b.setAttribute('aria-pressed',String(only===deleted));controls.append(b);
    }
    const search=E('input','xi-search');
    search.type='search';search.placeholder='Имя или @ник';search.autocomplete='off';
    search.spellcheck=false;search.maxLength=100;search.setAttribute('aria-label','Поиск по диалогам');
    search.value=dialogFilter;
    const label=conversation?'Показать предыдущие':'Показать ещё';
    const more=button(label,()=>load(Number(more.dataset.before)||0),'xi-action');
    let revision=0;
    search.oninput=()=>{
      dialogFilter=search.value;
      revision++;clearTimeout(debounce);
      more.hidden=true;list.replaceChildren();
      debounce=setTimeout(()=>{if(ticket===seq)load();},220);
    };
    main.append(controls);
    if(!conversation)main.append(search);
    if(conversation)main.append(more,list);else main.append(list,more);
    const render=entry=>{
      if(!conversation){
        const row=button('',()=>{dialogScroll=main.scrollTop;chat=entry;archive(st);},'xi-dialog');
        row.append(E('i','',Array.from(entry.name.trim())[0]||'•'),E('b','',entry.name),
          E('small','',entry.count+'  ›'));
        return row;
      }
      const bubble=E('article','xi-bubble'+(entry.outgoing?' mine':''));
      if(entry.deleted)bubble.append(E('small','xi-deleted','Удалено'));
      for(const [idx,v] of entry.versions.entries()){
        if(idx)bubble.append(E('small','','До изменения'));
        if(v.text)bubble.append(E('p','',v.text));
        if(v.file)bubble.append(button('Открыть вложение',e=>attachment(e.currentTarget,v),'xi-action'));
        else if(v.media)bubble.append(E('small','','Вложение без сохранённой копии'));
      }
      if(!entry.versions.length)bubble.append(E('p','','Исходное сообщение не поступило в архив.'));
      bubble.append(E('time','',date(entry.at)));
      return bubble;
    };
    async function load(before=0){
      const generation=++revision, query=search.value.trim();
      more.hidden=false;more.disabled=true;more.textContent='Загрузка…';
      more.dataset.before=before;
      const alert=root.querySelector('.xi-alert');
      if(alert)alert.hidden=true;
      try{
        const path=(conversation?'messages?chat='+conversation.id+'&':'dialogs?')+'deleted='+Number(deleted)+'&before='+before;
        const r=!conversation&&query?await get('dialogs/search',{method:'POST',body:{query,deleted,before}}):await get(path);
        if(ticket!==seq||generation!==revision)return;
        const rows=r.items.map(render);
        const height=main.scrollHeight, previous=main.scrollTop;
        if(!before)list.replaceChildren();
        if(conversation)list.prepend(...rows.reverse());else list.append(...rows);
        if(!list.children.length)list.append(E('p','xi-note',!conversation&&query?'Ничего не найдено. Проверьте имя или ник.':
          deleted?'Удалённых сообщений пока нет.':'Здесь появятся сохранённые сообщения.'));
        more.hidden=!r.next;more.dataset.before=r.next;
        if(conversation){
          // Older pages are inserted above the viewport. Keep the same bubble
          // under the user's finger instead of resetting to either end.
          main.scrollTop=before?previous+main.scrollHeight-height:main.scrollHeight;
        }else if(returning&&!before){
          main.scrollTop=dialogScroll;returning=false;
        }
      }catch(e){if(ticket===seq&&generation===revision)issue(e.message);}
      finally{if(generation===revision){more.disabled=false;more.textContent=label;}}
    }
    load();
    schedule();
  }
  function schedule(){
    clearTimeout(refresh);
    if(root.hidden||document.hidden)return;
    const pending=['queued','sending'].includes(current?.request?.state);
    const delay=pending?2500:current?.request?.cooldown?Math.min(30000,current.request.cooldown*1000+300):30000;
    refresh=setTimeout(()=>{if(!busy)update(true);else schedule();},delay);
  }
  async function update(auto=false){
    const ticket=seq;
    try{
      const data=await get('status');
      if(ticket!==seq||root.hidden||(auto===true&&busy))return;
      if(restricted&&data.owner){close();return;}
      if(page==='settings'){
        if(auto!==true || viewSignature(data)!==viewSignature(current)) settings(data);
        else refreshClocks(data);
        countdown(data);
      }else if(!auto||current?.enabled!==data.enabled)archive(data);
      current=data;
    } catch(e){
      if(ticket===seq){
        if(restricted&&auto===true)close();
        else issue(e.message||'Нет связи с XASS');
      }
    }finally{schedule();}
  }
  function open(which,initial){
    if(root.hidden) focus=document.activeElement;
    page=which;chat=null;dialogFilter='';dialogScroll=0;
    if(initial){
      current=initial;
      if(which==='settings'){settings(initial);countdown(initial);}else archive(initial);
      schedule();return;
    }
    shell().append(E('p','xi-note','Открываем архив…'),button('Обновить',()=>update(),'xi-action'));
    update();
  }
  function install(){
    for(const entry of document.querySelectorAll('[data-inbox]')){
      entry.hidden=!X()?.state?.owner||X()?.demo||X()?.state.boot?.archive?.mode!=='synology';
      entry.onclick=()=>open(entry.dataset.inbox);
    }
  }
  document.addEventListener('xass:boot',install);
  document.addEventListener('xass:logout',()=>{if(!root.hidden) close();});
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!root.hidden&&!restricted)close();});
  document.addEventListener('visibilitychange',()=>{
    if(!root.hidden&&!document.hidden) update(true);
  });
  window.addEventListener('pagehide',()=>{if(!root.hidden)close();});
  window.XassInbox={open,guest:async()=>{
    try{
      const data=await get('status');
      if(data.owner)return false;
      restricted=true;
      document.getElementById('app').hidden=true;
      document.getElementById('tabs').hidden=true;
      open(new URLSearchParams(location.search).get('view')==='inbox-settings'?'settings':'archive',data);
      return true;
    }catch{return false;}
  }};
})();
