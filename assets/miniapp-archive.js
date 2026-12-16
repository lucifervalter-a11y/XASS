/* XASS inbox. Personal data is held only while the archive is open. */
(() => {
  'use strict';
  const X = window.XASS, $ = id => document.getElementById(id);
  const room = $('archiveRoom'), list = $('conversationList'), stream = $('archiveStream');
  const mediaNames = {photo:'Фотография', video:'Видео', video_note:'Кружок', voice:'Голосовое',
    document:'Документ', animation:'Анимация', sticker:'Стикер', audio:'Аудио'};
  const filters = {all:'Все сообщения', delete:'Удалённые', edit:'Изменённые', media:'Вложения'};
  const time = new Intl.DateTimeFormat('ru', {hour:'2-digit',minute:'2-digit'});
  const date = new Intl.DateTimeFormat('ru', {day:'numeric', month:'long', year:'numeric'});
  const short = new Intl.DateTimeFormat('ru', {day:'numeric', month:'short'});
  const startOfDay = dt => new Date(dt.getFullYear(), dt.getMonth(), dt.getDate()).getTime();
  function stamp(value, mode) {
    if (!value) return '';
    const dt = new Date(value), now = new Date();
    if (!Number.isFinite(dt.getTime())) return '';
    if (mode === 'time') return time.format(dt);
    if (startOfDay(dt) === startOfDay(now)) return mode === 'short' ? time.format(dt) : 'Сегодня';
    now.setDate(now.getDate() - 1);
    if (startOfDay(dt) === startOfDay(now)) return 'Вчера';
    return mode === 'short' ? short.format(dt) : date.format(dt);
  }
  const el = (kind, css, text) => {
    const node = document.createElement(kind);
    node.className = css;
    if (text != null) node.textContent = text;
    return node;
  };
  function button(css, text, label, action) {
    const b = el('button', css, text);
    b.type = 'button';
    if (label) b.setAttribute('aria-label', label);
    b.onclick = action;
    return b;
  }
  const idOK = id => Number.isSafeInteger(id) && id > 0;
  const FEED = 'changes';
  let account = 0, grantTimer = null, grantVersion = 0;
  let clients = [], active = null, messages = [], mode = 'all', more = false;
  let listVersion = 0, pageVersion = 0, shown = false, inFlight = null;
  let mediaAbort = new AbortController(), avatarAbort = new AbortController();
  const mediaURLs = new Set(), avatarURLs = new Set();
  function release(urls) { for (const url of urls) URL.revokeObjectURL(url); urls.clear(); }
  function forgetMedia() {
    mediaAbort.abort();
    mediaAbort = new AbortController();
    release(mediaURLs);
  }
  function notice(msg = '') {
    $('archiveNotice').hidden = !msg;
    $('archiveNotice').textContent = msg;
  }
  function summary(data) {
    $('archiveSummary').textContent = [Number(data.messages||0).toLocaleString('ru')+' сообщений',
      'удалено '+(data.deleted||0), 'вложений '+(data.media||0)].join(' · ');
  }
  function face(node, item) {
    const name = (item.title || 'Диалог').trim();
    node.textContent = name.split(/\s+/).slice(0,2).map(p=>Array.from(p)[0]||'').join('').toLocaleUpperCase('ru');
    node.style.setProperty('--tone', String((Math.abs(item.chat_id) * 137) % 310));
    node.setAttribute('aria-hidden','true');
  }
  const auth = () => X.initData ? {'X-Telegram-Init-Data': X.initData} : {};
  async function avatars(queue) {
    avatarAbort.abort();
    avatarAbort = new AbortController();
    const ctrl = avatarAbort;
    release(avatarURLs);
    // Tokenless Synology web worker cannot make calls to Telegram for new avatars.
    if (X.demo || X.state.boot?.archive?.mode === 'synology') return;
    async function consume() {
      while (queue.length && !ctrl.signal.aborted) {
        const [holder, id] = queue.shift();
        try {
          const resp = await fetch('/proxy.php?_passthrough=1&_p='+encodeURIComponent('/api/mini/conversations/'+id+'/avatar'),
            {credentials:'include',headers:auth(),cache:'no-store',signal:ctrl.signal});
          if (!resp.ok) continue;
          const data = await resp.blob();
          if (!holder.isConnected || ctrl.signal.aborted || !/^image\/(jpeg|png|webp)$/.test(data.type)) continue;
          const img = el('img','');
          img.alt = '';
          img.src = URL.createObjectURL(data);
          avatarURLs.add(img.src);
          holder.replaceChildren(img);
        } catch { /* initials are the fallback */ }
      }
    }
    await Promise.all([consume(),consume(),consume()]);
  }
  function renderList() {
    const feed = $('archiveFeed');
    feed.hidden = X.state.boot?.archive?.mode !== 'synology' || !['delete','edit'].includes(mode);
    feed.textContent = mode === 'edit' ? 'Все правки моих диалогов' : 'Все удаления моих диалогов';
    feed.setAttribute('aria-pressed',String(active===FEED));
    const q = $('conversationSearch').value.trim().toLocaleLowerCase('ru');
    const queue = [], frag = document.createDocumentFragment();
    for (const chat of clients) {
      const field = {delete:'deleted',edit:'edited',media:'media'}[mode];
      if ((field && !Number(chat[field])) || (q && !(chat.title+' '+chat.last_text).toLocaleLowerCase('ru').includes(q))) continue;
      const row = el('div','xa-row');
      row.classList.toggle('selected', active === chat.chat_id);
      const open = button('xa-open',null,null,()=>show(chat.chat_id));
      if (active === chat.chat_id) open.setAttribute('aria-current','true');
      const badge = el('span','xa-face');
      face(badge, chat);
      if (queue.length < 20) queue.push([badge, chat.chat_id]);
      const text = el('span','xa-label');
      const title = el('span','xa-title');
      title.append(el('strong','', chat.title || 'Диалог'),el('time','',stamp(chat.last_date, 'short')));
      const note = el('span','xa-preview');
      const desc = mode === 'delete' ? chat.last_deleted_text : mode === 'edit' ? chat.last_edited_text : chat.last_text;
      note.append(el('span','', desc || (field ? filters[mode] : 'Нет текста')));
      if (chat.deleted) {
        const count = el('span','xa-removed',chat.deleted);
        count.setAttribute('aria-label','Удалено: '+chat.deleted);
        note.append(count);
      }
      text.append(title,note);
      open.append(badge,text);
      const pin = button('xa-pin',null,(chat.pinned?'Открепить ':'Закрепить ')+(chat.title||'диалог'),async()=>{
        pin.disabled = true;
        try {
          const r = await X.api('conversations/'+chat.chat_id+'/pin',{method:'POST',body:{pinned:!chat.pinned}});
          if (!r.data?.ok) throw Error();
          await refresh();
        } catch { if (pin.isConnected) notice('Не удалось изменить закрепление.'); }
        finally { pin.disabled=false; }
      });
      pin.setAttribute('aria-pressed',String(!!chat.pinned));
      pin.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 3h8l-1 8 4 4H5l4-4zM12 15v6"/></svg>';
      row.append(open,pin);
      frag.append(row);
    }
    if (!frag.childNodes.length) frag.append(el('p','xa-empty',q?'Ничего не найдено':'В этом разделе пока нет диалогов'));
    list.replaceChildren(frag);
    avatars(queue);
  }
  async function fetchMedia(file, host, btn) {
    const signal = mediaAbort.signal;
    btn.disabled = true;
    btn.textContent = 'Загружаю…';
    try {
      const url = '/proxy.php?_binary=1&_p='+encodeURIComponent('/api/mini/media/'+file.id);
      const response = await fetch(url,{headers:auth(), credentials:'include',cache:'no-store',signal});
      if (!response.ok || Number(response.headers.get('X-XASS-Status')||response.status)>=400) throw Error();
      const blob = await response.blob();
      if (signal.aborted || !host.isConnected || !blob.size) return;
      const type = blob.type.split(';')[0];
      const tag = /^image\/(jpeg|gif|png|webp)$/.test(type) ? 'img' :
        /^video\/(mp4|webm|quicktime)$/.test(type) ? 'video' :
        /^audio\/(aac|ogg|mp4|mpeg|webm|wav|x-wav)$/.test(type) ? 'audio' : 'a';
      const view = el(tag, 'xa-file');
      const src = URL.createObjectURL(tag === 'a' ? blob.slice(0,blob.size,'application/octet-stream') : blob);
      mediaURLs.add(src);
      if (tag === 'a') {
        view.download='XASS-'+file.id+'.bin'; view.href=src; view.textContent='Сохранить файл';
      } else {
        if (tag === 'img') view.alt='Вложение';
        else { view.controls=true; view.preload='metadata'; view.playsInline=true; }
        view.src=src;
      }
      host.replaceChildren(view);
    } catch { btn.disabled=false; btn.textContent='Файл недоступен · повторить'; }
  }
  function bubble(m) {
    const row = el('article','xa-post'+(m.direction==='outgoing'?' sent':'')+(m.deleted?' removed':''));
    row.dataset.message=String(m.id);
    row.setAttribute('aria-label',m.direction==='outgoing'?'Вы':'Собеседник');
    const text = (value, css='xa-text') => {
      const p=el('p',css,value);
      p.dir='auto'; return p;
    };
    if (active===FEED) {
      const peer = !m.linked_account && clients.find(c=>c.chat_id===m.chat_id);
      const source = m.linked_account ? 'ID '+m.linked_account+' · ' : account===-1?'Основной · ':'';
      const title = source + (peer?.title || m.chat_title || 'Личный диалог');
      row.append(peer ? button('xa-source',title,'Открыть диалог: '+title,()=>{
        setMode('all');show(m.chat_id);
      }) : text(title,'xa-source'));
    }
    if (m.forwarded_from) row.append(text('Переслано от '+m.forwarded_from,'xa-forward'));
    if (m.reply) row.append(text(m.reply.text || 'Ответ на сообщение','xa-quote'));
    if (m.text) row.append(text(m.text));
    const files = Array.isArray(m.media) ? m.media.filter(x=>idOK(x.id)) : [];
    for (const file of files) {
      const holder = el('div','xa-attachment');
      const btn=button('xa-load',mediaNames[file.type]||'Вложение',null,()=>fetchMedia(file,holder,btn));
      holder.append(btn); row.append(holder);
    }
    const statuses = {queued:'Вложение в очереди · обновите позже',remote:'Файл доступен по запросу в боте, локальной копии нет'};
    if (!files.length && statuses[m.media_state]) row.append(text(statuses[m.media_state],'xa-muted'));
    else if (!m.text && !files.length) row.append(text(m.deleted?'Есть отметка об удалении, но исходник не поступил.':'Без текста','xa-muted'));
    if (m.reactions?.length) row.append(text(m.reactions.map(x=>typeof x==='string'?x:x.reaction||'').join(' '),'xa-reactions'));
    const changes = (m.revisions||[]).filter(r=>r.event!=='delete');
    if (changes.length>1) {
      const details=el('details','xa-history');
      details.append(el('summary','','Версии · '+changes.length));
      for (const entry of changes) {
        const heading = (entry.event==='edit'?'Правка':'Оригинал')+' · '+stamp(entry.date,'day')+' '+stamp(entry.date,'time');
        details.append(el('small','',heading),text(entry.text || 'Вложение'));
      }
      row.append(details);
    }
    const meta = el('footer','xa-meta');
    if (m.edited) meta.append(el('span','','Изменено'));
    if (m.deleted) {
      const different = m.deleted_at && stamp(m.date,'day') !== stamp(m.deleted_at,'day');
      const suffix = m.deleted_at ? ' '+(different?stamp(m.deleted_at,'day')+' ':'')+stamp(m.deleted_at,'time') : '';
      meta.append(el('span','xa-del','Удалено'+suffix));
    }
    meta.append(el('time','',stamp(m.date,'time')));
    row.append(meta);
    return row;
  }
  function filtered() {
    const q = $('threadQuery').value.trim().toLocaleLowerCase('ru');
    return q ? messages.filter(m=>[m.text, ...(m.revisions||[]).map(r=>r.text)].some(
      t=>t && String(t).toLocaleLowerCase('ru').includes(q))) : messages;
  }
  function renderThread() {
    forgetMedia();
    const frag = document.createDocumentFragment(), hits = filtered();
    let previous = '';
    for (const item of hits) {
      const day = stamp(active===FEED ? item.changed_at || item.date : item.date,'day');
      if (previous !== day) {
        frag.append(el('div','xa-day',day));
        previous = day;
      }
      frag.append(bubble(item));
    }
    if (!hits.length) frag.append(el('p','xa-empty',messages.length?'В загруженных записях совпадений нет.':'Здесь пока нет сообщений.'));
    $('threadHits').textContent=String(hits.length);
    $('threadMessages').replaceChildren(frag);
    $('threadMore').hidden=!more;
    $('threadAI').disabled=active===FEED || !hits.some(m=>m.text);
    $('threadStatus').textContent=filters[mode]+' · '+messages.length+(more?'+':'');
    bottomButton();
  }
  const bottomButton = () => { $('threadBottom').hidden=stream.scrollHeight-stream.clientHeight-stream.scrollTop<125; };
  const bottom = () => {stream.scrollTop=stream.scrollHeight;bottomButton();};
  const resetFind=()=>{ $('threadTools').hidden=true;$('threadQuery').value='';$('threadFind').setAttribute('aria-expanded','false'); };
  function closeThread() {
    pageVersion++;
    grantVersion++;
    clearInterval(grantTimer); grantTimer=null;
    account=0;
    $('archiveFeed').setAttribute('aria-pressed','false');
    active=null;
    messages=[];
    more=false;
    resetFind();
    forgetMedia();
    room.classList.remove('in-thread');
    $('conversationThread').hidden=true;
    $('threadTitle').textContent=$('threadFace').textContent=$('threadStatus').textContent='';
    $('threadMessages').replaceChildren();
    for (const node of list.querySelectorAll('.selected')) {
      node.classList.remove('selected');node.querySelector('.xa-open')?.removeAttribute('aria-current');
    }
  }
  async function show(id, before=0, scope=account) {
    const feed=id===FEED && ['edit','delete'].includes(mode);
    const chat=feed ? {title:mode==='delete'?'Все удаления':'Все правки',chat_id:0} : clients.find(c=>c.chat_id===id);
    if (!chat || !shown) return;
    if (active!==id) {
      closeThread();
      if (feed) account=scope;
      active=id;
      room.classList.add('in-thread');
      $('conversationThread').hidden=false;
      $('threadMessages').replaceChildren(el('p','xa-empty','Загрузка…'));
      $('threadMore').hidden=true;
      $('threadAI').disabled=true;
      renderList();
    }
    $('threadTitle').textContent=account===-1?'Все аккаунты':account?'ID '+account:chat.title||'Диалог';
    face($('threadFace'),chat);
    const gen=++pageVersion;
    notice();
    $('threadMore').disabled=true;
    stream.setAttribute('aria-busy','true');
    try {
      const params = new URLSearchParams({limit:80,before,deleted_only:mode==='delete',
        edited_only:mode==='edit',media_only:mode==='media'});
      const r=await X.api(feed ? 'archive/changes?'+new URLSearchParams({kind:mode,limit:80,before,account})
                              : 'conversations/'+id+'?'+params);
      if (gen!==pageVersion) return;
      if (r.status===401 || r.status===403) { wipe(); return; }
      if (!r.data?.ok || !Array.isArray(r.data.messages)) throw Error();
      const page=r.data.messages.filter(m=>idOK(m.id)&&(feed ? idOK(m.chat_id) : m.chat_id==null || m.chat_id===id));
      const ids=new Set(messages.map(m=>m.id));
      const incoming=before?page.filter(m=>!ids.has(m.id)&&(feed || m.id<before)):page;
      if (account && !grantTimer) grantTimer=setInterval(checkGrant,15000);
      const prevHeight=stream.scrollHeight,prevTop=stream.scrollTop;
      messages=before?[...incoming,...messages]:incoming;
      more=!!r.data.has_more && !!incoming.length;
      renderThread();
      if (before) stream.scrollTop=prevTop+stream.scrollHeight-prevHeight;
      else bottom();
    } catch {
      if (gen!==pageVersion) return;
      if (!messages.length) $('threadMessages').replaceChildren(el('p','xa-empty','Не удалось открыть переписку.'));
      notice('Не удалось получить сообщения. Обновите архив.');
    } finally {
      if (gen===pageVersion) { $('threadMore').disabled=false; stream.setAttribute('aria-busy','false'); }
    }
  }
  async function refresh() {
    if (!shown) return;
    if (inFlight) return inFlight;
    const gen=++listVersion;
    list.setAttribute('aria-busy','true');
    $('conversationsRefresh').disabled=true;
    notice();
    inFlight=(async()=>{
      try {
        const r=await X.api('conversations');
        if (gen!==listVersion) return;
        if (r.status===401 || r.status===403) { wipe();return; }
        if (!r.data?.ok || !Array.isArray(r.data.chats)) throw Error();
        clients=r.data.chats.filter(c=>Number.isSafeInteger(c.chat_id)&&c.chat_id!==0);
        summary(r.data.archive||{});
        renderList();
        if (active && (active===FEED || clients.some(c=>c.chat_id===active))) await show(active);
        else if (active) closeThread();
      } catch {
        if (gen===listVersion) notice('Не удалось обновить архив. Проверьте соединение.');
      } finally {
        if(gen===listVersion) {
          list.setAttribute('aria-busy','false'); $('conversationsRefresh').disabled=false; inFlight=null;
        }
      }
    })();
    return inFlight;
  }
  function wipe() {
    shown=false;
    listVersion++;
    inFlight=null;
    closeThread();
    clients=[];
    list.replaceChildren();
    $('archiveSummary').textContent=$('conversationSearch').value=$('threadHits').textContent='';
    avatarAbort.abort();
    release(avatarURLs);
    notice();
    setMode('all');
  }
  function setMode(next) {
    mode=next;
    for (const btn of $('archiveFilters').children) btn.setAttribute('aria-pressed',String(btn.dataset.filter===mode));
    if (shown) { closeThread(); renderList(); }
  }
  function sync() {
    const visible=!!room.closest('.cc-panel.active')&&$('view-tools').classList.contains('on')&&X.state.owner;
    if (visible && !shown) {shown=true;refresh();}
    else if (!visible && shown) wipe();
  }
  $('threadBack').onclick=()=>{ const focused=list.querySelector('[aria-current=true]');closeThread();focused?.focus({preventScroll:true}); };
  $('threadMore').onclick=()=>{if (active && more) show(active,messages[0].id);};
  $('archiveFeed').onclick=()=>show(FEED);
  $('threadFind').onclick=()=>{
    if ($('threadTools').hidden) {
      $('threadTools').hidden=false;
      $('threadFind').setAttribute('aria-expanded','true');
      $('threadQuery').focus();
    } else { resetFind();renderThread();bottom(); }
  };
  $('threadQuery').oninput=renderThread;
  $('threadQuery').onkeydown=e=>{ if(e.key==='Escape') $('threadFind').click(); };
  $('conversationSearch').oninput=renderList;
  $('conversationsRefresh').onclick=refresh;
  $('threadBottom').onclick=bottom;
  stream.onscroll=bottomButton;
  $('threadAI').onclick=()=> {
    if (active===FEED || !active) return;
    const rows=filtered().filter(m=>m.text).slice(-20).map(m=>({author:m.direction==='outgoing'?'Я':'Собеседник',text:m.text}));
    if (rows.length) window.XASSAssistant?.review(rows);
  };
  for (const btn of $('archiveFilters').children) btn.onclick=()=>setMode(btn.dataset.filter);
  for (const type of ['xass:panel','xass:view','xass:boot']) document.addEventListener(type,sync);
  document.addEventListener('xass:logout',wipe);
  addEventListener('pagehide',wipe);
  addEventListener('pageshow',sync);
  async function checkGrant() {
    if (!account || !shown) return;
    const gen=grantVersion;
    let linked=null;
    try {
      const r=await X.api('archive/links');
      if(r.data?.ok && Array.isArray(r.data.linked)) linked=r.data.linked;
    } catch {}
    if(gen!==grantVersion) return;
    if (!linked || (account>0 && !linked.includes(account)) ||
         messages.some(m=>m.linked_account && !linked.includes(m.linked_account))) {
      closeThread();
      notice('Доступ изменился или не удалось его подтвердить. Обновите раздел «Сервер».');
    }
  }
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden && account) closeThread();
  });
  async function openChanges(scope=0,filter='delete') {
    if (!X.state.owner || X.state.boot?.archive?.mode!=='synology') return;
    X.showView('tools');
    document.querySelector('[data-cc-panel="archive"]')?.click();
    sync();
    if (!shown) return;
    setMode(filter==='edit'?'edit':'delete');
    await show(FEED,0,scope);
  }
  window.XASSArchive={refresh,summary,openChanges};
  sync();
})();
