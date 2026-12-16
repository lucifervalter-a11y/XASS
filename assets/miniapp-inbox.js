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
  const objects = new Set();
  let restricted=false, seq=0, refresh, focus, current, page, chat, deleted=false, busy=false;
  function clear(){
    seq++; clearTimeout(refresh);
    objects.forEach(url=>URL.revokeObjectURL(url)); objects.clear();
    root.replaceChildren();
  }
  function close(){
    clear(); current=chat=null; root.hidden=true;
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
  function shell(){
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
    requestAnimationFrame(()=>{main.scrollTop=prev;});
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
  function field(group,k,v){
    const line=E('div','xi-field');
    line.append(E('span','',k),E('span','xi-value',v));group.append(line);
  }
  const alertText='Карточки будут содержать имя и текст переписки. Их может показать экран блокировки. Включить для вашей лички с XASS?';
  function toggle(box,name,on,yes,no,question=''){
    const b=button('',()=>change(on?no:yes,on?'':question),'xi-switch');
    b.append(E('span','',name),E('i'));b.setAttribute('role','switch');
    b.setAttribute('aria-checked',String(on));box.append(b);
  }
  function consent(main,st){
    main.append(E('h2','',st.revoked?'Доступ отозван':'Архив на паузе'),
      E('p','xi-note',st.revoked?'Вы отозвали согласие на сохранение.':
        'XASS может сохранять сообщения, правки и доступные вложения из подключённых личных диалогов на сервере. История хранится до удаления или отзыва согласия. Одноразовые и защищённые вложения не копируются.'));
    if(!st.revoked) main.append(button('Включить сохранение',()=>change('enable',
      'Разрешить сохранение новых сообщений из ваших подключённых личных диалогов на сервере XASS?'),'xi-primary'));
  }
  function settings(st){
    const main=shell();
    if(st.enabled){
      main.append(E('h2','','Уведомления'));
      const active=st.digests&&st.cards&&st.sound;
      const preview=E('div','xi-preview');
      preview.append(E('small','','XASS    ·    ПРИМЕР'), E('b','',st.cards?'Удалено  ←  Личный диалог':'Изменения в архиве'),
        E('p','',st.cards?'Текст удалённого сообщения':'1 удаление и 1 правка'));
      main.append(preview);
      if(!active) main.append(button('Включить карточки со звуком',()=>change('restore',alertText),'xi-primary'));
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
    field(d,'Telegram Business',st.connected?'Подключён':'Нет привязки');
    if(st.enabled){
      field(d,'Сохранение',({SAVE_FULL:'Текст и файлы',SAVE_BASIC:'Текст',SAVE_PRIVATE_ONLY:'Личные чаты'})[st.mode]||'Выключено на сервере');
      field(d,'Тихие часы',st.quiet?'Сейчас действуют':'Не действуют');
      for(const [k,v] of [['create','Сообщение'],['edit','Правка'],['delete','Удаление']]) field(d,v,date(st.events[k]));
    }
    const reason=st.last?'Последнее удаление: '+st.last.reason+'.':'Telegram ещё не передавал удалений в этот архив.';
    main.append(E('p','xi-note',st.connected?reason:'Проверьте в Telegram: Настройки → Telegram для бизнеса → Чат-боты. Подключите XASS и выберите нужные диалоги.'));
    const check=E('div','xi-box');main.append(check);
    const task=st.request, pending=['queued','sending'].includes(task?.state);
    const add=(text,kind,message='')=>{
      const b=button(text,()=>change(kind,message,true,kind==='replay'?st.last.version:0),'xi-action');
      b.disabled=pending||task?.cooldown>0;check.append(b);
    };
    add('Прислать тестовую карточку','test');
    add('Проверить привязку в Telegram','binding');
    if(st.last?.version) add('Повторить последнее удаление','replay',
      'Отправить одну карточку с текстом последнего удаления в вашу личку с ботом?');
    if(task){
      const what={test:'Тест',replay:'Повтор',binding:'Привязка'}[task.kind];
      const result=E('p','xi-note',(what||'Запрос')+' · '+date(task.at)+'\n'+(outcomes[task.state]||'Нет ответа')+
        (!pending&&task.cooldown>0?' · Повтор через '+task.cooldown+' с':''));
      result.role='status';main.append(result);
    }
    main.append(button('Обновить состояние',update,'xi-action'));
    if(st.enabled) main.append(button('Приостановить сохранение',()=>change('pause',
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
  function archive(st){
    const main=shell();
    if(!st.enabled){consent(main,st);return;}
    if(chat) main.append(button('‹  Все диалоги',()=>{chat=null;archive(st);},'xi-action'));
    main.append(E('h2','',chat?chat.name:'Сообщения'));
    const controls=E('div','xi-nav'), list=E('div','xi-list');
    for(const [name,only] of [['Все',false],['Удалённые',true]]){
      const b=button(name,()=>{deleted=only;archive(st);});
      b.setAttribute('aria-pressed',String(only===deleted));controls.append(b);
    }
    const search=E('input','xi-search');search.type='search';search.placeholder='Поиск по диалогам';
    const more=button('Показать ещё',()=>load(+more.dataset.before),'xi-action');
    const filter=()=>{
      const q=search.value.toLocaleLowerCase().trim();
      for (const n of list.children) n.hidden=!n.textContent.toLocaleLowerCase().includes(q);
    };
    search.oninput=filter;
    main.append(controls); if(!chat)main.append(search);
    main.append(list,more);const ticket=seq;
    async function load(before=0){
      more.disabled=true;more.textContent='Загрузка…';
      try{
        const path=(chat?'messages?chat='+chat.id+'&':'dialogs?')+'deleted='+Number(deleted)+'&before='+before;
        const r=await get(path);
        if(ticket!==seq)return;
        for(const entry of r.items){
          if(!chat){
            const row=button('',()=>{chat=entry;archive(st);},'xi-dialog');
            row.append(E('i','',Array.from(entry.name.trim())[0]||'•'),E('b','',entry.name),
              E('small','',entry.count+'  ›'));list.append(row);
          }else{
            const bubble=E('article','xi-bubble'+(entry.outgoing?' mine':''));
            if(entry.deleted)bubble.append(E('small','xi-deleted','Удалено'));
            for(const [idx,v] of entry.versions.entries()){
              if(idx)bubble.append(E('small','','До изменения'));
              if(v.text)bubble.append(E('p','',v.text));
              if(v.file)bubble.append(button('Открыть вложение',e=>attachment(e.currentTarget,v),'xi-action'));
              else if(v.media)bubble.append(E('small','','Вложение без сохранённой копии'));
            }
            if(!entry.versions.length)bubble.append(E('p','','Исходное сообщение не поступило в архив.'));
            bubble.append(E('time','',date(entry.at)));list.append(bubble);
          }
        }
        if(!chat) filter();
        if(!list.children.length)list.append(E('p','xi-note',deleted?'Удалённых сообщений пока нет.':'Здесь появятся сохранённые сообщения.'));
        more.hidden=!r.next;more.dataset.before=r.next;
      }catch(e){if(ticket===seq)issue(e.message);}
      finally{more.disabled=false;more.textContent='Показать ещё';}
    }
    load();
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
      if(ticket!==seq||root.hidden)return;
      if(restricted&&data.owner){close();return;}
      if(page==='settings'){
        if(auto!==true || JSON.stringify(data)!==JSON.stringify(current)) settings(data);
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
    page=which;chat=null;
    if(initial){current=initial;which==='settings'?settings(initial):archive(initial);schedule();return;}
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
