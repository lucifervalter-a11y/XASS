'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '..');
const workerSource = fs.readFileSync(path.join(root, 'sw.js'), 'utf8');
const pageSource = fs.readFileSync(path.join(root, 'miniapp.php'), 'utf8');
const offlineSource = fs.readFileSync(path.join(root, 'offline.html'), 'utf8');
const origin = 'https://xass.example';

function workerHarness() {
  const handlers = new Map(), stores = new Map(), requests = [];
  const key = request => new URL(typeof request === 'string' ? request : request.url, origin).href;
  const harness = {
    offline: false, quotaExceeded: false, requests,
    caches: {
      async open(name) {
        if (!stores.has(name)) stores.set(name, new Map());
        const entries = stores.get(name);
        return {
          async addAll(urls) { for (const url of urls) entries.set(key(url), new Response('cached:' + url)); },
          async match(request) { return entries.get(key(request))?.clone(); },
          async put(request, response) {
            if (harness.quotaExceeded) throw new Error('Quota exceeded');
            entries.set(key(request), response.clone());
          }
        };
      },
      async keys() { return [...stores.keys()]; },
      async delete(name) { return stores.delete(name); },
      async match(request) {
        for (const entries of stores.values()) if (entries.has(key(request))) return entries.get(key(request)).clone();
      }
    },
    async dispatch(url, mode = 'cors') {
      let response;
      handlers.get('fetch')({
        request: {url: new URL(url, origin).href, method: 'GET', mode},
        respondWith(value) { response = Promise.resolve(value); }
      });
      return response ? await response : null;
    },
    async install() {
      let pending;
      handlers.get('install')({waitUntil(value) { pending = value; }});
      await pending;
    }
  };
  const context = vm.createContext({
    URL, Response, console, caches: harness.caches,
    async fetch(request, options) {
      requests.push({url: key(request), options});
      if (harness.offline) throw new Error('Offline');
      return new Response('fresh:' + key(request));
    },
    self: {location: {origin}, addEventListener: (name, handler) => handlers.set(name, handler), skipWaiting() {}}
  });
  vm.runInContext(workerSource, context);
  return harness;
}

test('public pages and private routes never enter the PWA cache', async () => {
  const h = workerHarness();
  await h.install();
  for (const url of ['/profile.php', '/projects.php', '/vk-auth.php?code=example', '/proxy.php?_p=%2Fapi%2Fmini%2Fbootstrap', '/api/pwa/config']) {
    assert.equal(await h.dispatch(url, 'navigate'), null, url);
    assert.equal(await h.caches.match(url), undefined, url);
  }
});

test('offline app opens the offline page even when an old cache contains another page', async () => {
  const h = workerHarness();
  await h.install();
  const legacy = await h.caches.open('xass-shell-v7');
  await legacy.put('/miniapp.php?standalone=1', new Response('WRONG PROFILE PAGE'));
  h.offline = true;
  const response = await h.dispatch('/miniapp.php?standalone=1', 'navigate');
  assert.equal(await response.text(), 'cached:/offline.html');
});

test('offline fallback distinguishes device offline, server errors and desktop route failures', () => {
  const match = offlineSource.match(/<script>([\s\S]*?)<\/script>/);
  assert.ok(match, 'offline diagnostics script exists');
  const handlers = {};
  const nodes = new Map();
  const document = {
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, {textContent: '', hidden: false, addEventListener() {}});
      return nodes.get(id);
    },
    querySelectorAll() { return []; },
    createElement() { return {style: {}, setAttribute() {}, select() {}, remove() {}}; },
    body: {appendChild() {}},
    execCommand() { return false; }
  };
  const context = vm.createContext({
    document, console, AbortController, Date,
    navigator: {onLine: false, userAgent: 'Windows Telegram Desktop', platform: 'Win32', language: 'ru'},
    location: {hostname: 'redvps.site', pathname: '/miniapp.php', reload() {}},
    window: {isSecureContext: true, addEventListener(name, handler) { handlers[name] = handler; }},
    setTimeout() { return 1; }, clearTimeout() {},
    fetch: async () => { throw new TypeError('Failed to fetch'); }
  });
  vm.runInContext(match[1], context);
  assert.equal(context.classifyConnection({online: false}).kind, 'offline');
  assert.equal(context.classifyConnection({online: true, healthStatus: 503}).kind, 'server');
  const route = context.classifyConnection({online: true, healthError: 'TypeError'});
  assert.equal(route.kind, 'route');
  assert.equal(route.desktopAdvice, true);
  assert.match(route.summary, /VPN|DNS|HTTPS/);
  assert.doesNotMatch(offlineSource, /XASS сейчас без сети|Для входа и управления устройствами нужен интернет/);
});

test('offline fallback exposes safe copyable server diagnostics', () => {
  assert.match(offlineSource, /data-host>redvps\.site/);
  assert.match(offlineSource, /id="copyHost"/);
  assert.match(offlineSource, /id="copyReport"/);
  assert.match(offlineSource, /browser_online:/);
  assert.match(offlineSource, /health_status:/);
  assert.match(offlineSource, /VPN/);
  assert.doesNotMatch(offlineSource, /bot[_-]?token|authorization|initData/i);
  for (const match of offlineSource.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)) new vm.Script(match[1]);
});

test('online assets refresh stable URLs and remain available offline', async () => {
  const h = workerHarness();
  await h.install();
  const url = pageSource.match(/src="([^\"]*miniapp-control-center\.js\?[^\"]*)"/)[1];
  const fresh = await h.dispatch(url);
  assert.equal(await fresh.text(), 'fresh:' + origin + url);
  assert.equal(h.requests.at(-1).options.cache, 'no-cache');
  h.offline = true;
  const offline = await h.dispatch(url);
  assert.equal(await offline.text(), 'fresh:' + origin + url);
});

test('storage quota errors do not discard a successful network response', async () => {
  const h = workerHarness();
  await h.install();
  h.quotaExceeded = true;
  const response = await h.dispatch('/manifest.webmanifest');
  assert.equal(response.status, 200);
  assert.equal(await response.text(), 'fresh:' + origin + '/manifest.webmanifest');
});

function pageFunction(start, end) {
  const from = pageSource.indexOf(start);
  assert.ok(from >= 0, start);
  const to = pageSource.indexOf(end, from);
  assert.ok(to > from, end);
  return pageSource.slice(from, to);
}

function elements() {
  const nodes = new Map();
  return id => {
    if (!nodes.has(id)) nodes.set(id, {style: {}, after() {}, disabled: false, hidden: false, value: ''});
    return nodes.get(id);
  };
}

function homeDevicesPage(search = '', inbox = null) {
  const $ = elements();
  const state = {};
  const requests = [];
  const views = [];
  const events = [];
  $('app').hidden = $('homeDevices').hidden = true;
  $('homeDevices').setAttribute = (name, value) => { $('homeDevices')[name] = value; };
  const context = vm.createContext({
    $, state, URLSearchParams, location: {hash: '', search}, initData:inbox?'signed':'', demo:false,
    window:{XassInbox:inbox},
    Event, document: {dispatchEvent(e) { events.push(e.type); }},
    showView(name) { views.push(name); },
    loadConversations() {},
    requestAnimationFrame() {},
    api(path) {
      assert.equal(path, 'bootstrap');
      return new Promise((resolve, reject) => requests.push({resolve, reject}));
    },
    renderBoot(data) { state.boot = data; state.owner=!!data.user?.is_owner; $('app').hidden = false; },
    renderDeviceList() {}, renderSystemStatus() {}, renderScenarioDevices() {}, toast() {},
  });
  vm.runInContext(pageFunction('function setHomeDevicesState(', 'function showDeny(') +
    pageFunction('function showDeny(', '\nfunction '), context);
  return {$, requests, views, events, load: context.loadBoot};
}

test('Owner opens inbox settings once. A verified guest only gets the private archive.',async()=>{
  const opened=[];
  const inbox={guest:async()=>{opened.push('guest');return true;},open:name=>opened.push(name)};
  const owner=homeDevicesPage('?view=inbox-settings',inbox);
  for(let i=0;i<2;++i){
    const task=owner.load();
    owner.requests[i].resolve({status:200,data:{ok:true,user:{is_owner:true},sources:[]}});
    await task;
  }
  const secondary=homeDevicesPage('?view=models',inbox);
  const pending=secondary.load();
  secondary.requests[0].resolve({status:401,data:{ok:false}});
  await pending;
  assert.deepEqual(opened,['settings','guest']);
  assert.equal(secondary.$('app').hidden,true);
  assert.equal(secondary.$('gate').style.display,'none');
  assert.deepEqual(secondary.views,[]);
});

function reportHarness(){
  const source=fs.readFileSync(path.join(root,'assets/miniapp-inbox.js'),'utf8');
  const start=source.indexOf('  const phases =');
  const end=source.indexOf('  const objects =',start);
  assert.ok(start>0&&end>start);
  const scope=vm.createContext({});
  vm.runInContext(source.slice(start,end),scope);
  assert.equal(typeof scope.deliveryReport,'function');
  return scope.deliveryReport;
}

test('Personal delivery report preview is explicit, clipboard refusal selects only the report',async()=>{
  const source=fs.readFileSync(path.join(root,'assets/miniapp-inbox.js'),'utf8');
  const controls=[], copies=[];
  const E=(tag,cls,label)=>{const node={tag,className:cls,textContent:label||'',isConnected:true,
    append(){},setAttribute(){},focus(){this.focused=true;},select(){this.selected=true;}};
    controls.push(node);return node;};
  const button=(label,action)=>Object.assign(E('button','',label),{action});
  const scope=vm.createContext({E,button,X:()=>({copyText:async text=>{copies.push(text);return copies.length===1;}}),
    deliveryReport:reportHarness()});
  vm.runInContext(source.slice(source.indexOf('  function reportPanel('),source.indexOf('  function settings(')),scope);
  scope.reportPanel(E('div'),{worker:'online',events:{},last:{reason:'sensitive'}},false);
  const preview=controls.find(n=>n.tag==='textarea'), copy=controls.find(n=>n.tag==='button');
  const message=controls.find(n=>n.role==='status');
  assert.equal(controls.find(n=>n.tag==='details').open,false);
  assert.equal(preview.readOnly,true);
  assert.match(preview.value,/На связи/);
  assert.doesNotMatch(preview.value,/sensitive/);
  assert.equal(copies.length,0);
  const expected=preview.value;
  preview.value='injected data';
  await copy.action();
  assert.equal(message.textContent,'Отчёт скопирован');
  await copy.action();
  assert.equal(preview.focused,true);
  assert.equal(preview.selected,true);
  assert.match(message.textContent,/вручную/);
  assert.equal(preview.value,expected);
  assert.deepEqual(copies,[expected,expected]);
});

test('Personal delivery report uses a fixed local vocabulary and never includes messages, ids, keys or dates',()=>{
  const report=reportHarness();
  const sensitive='private-label#1234555';
  const base={enabled:true,connected:true,digests:true,cards:true,sound:true,
    worker:'online',mode:'SAVE_FULL',lag:78,quiet:true,quiet_silent:false,owner:true,
    events:{create:1766011200,edit:1766011300,delete:1766011400},
    last:{has_text:true,state:'quiet_card',version:998712,content:sensitive,reason:sensitive},
    request:{kind:'test',state:'sent',at:1817292275,body:sensitive,version:234588},
    token:sensitive,name:sensitive,id:984323,server:'https://private.invalid'};
  const body=report(base);
  assert.match(body,/На связи/);
  assert.match(body,/без звука/);
  assert.match(body,/Тест: Telegram принял карточку/);
  assert.match(body,/отложено/);
  assert.doesNotMatch(body,/private|998712|17660|18172|984323|234588|https:|#/);
  assert.equal(body,report({...base,owner:false,events:{create:1,edit:2,delete:3},
    request:{kind:'test',state:'sent'},last:{has_text:true,state:'quiet_card'}}));
  const unknown=report({...base,worker:sensitive,lag:998712,mode:sensitive,
    last:{state:sensitive,reason:sensitive,content:sensitive},
    request:{state:'__proto__',kind:'constructor',at:998712}});
  assert.doesNotMatch(unknown,/private|998712|object Object|constructor|function|https:|#/);
  assert.match(unknown,/Нет отчёта/);
});

test('Personal delivery report distinguishes archive only, quiet sound and rejected receipt',()=>{
  const report=reportHarness();
  const base={worker:'online',mode:'SAVE_BASIC',enabled:true,connected:true,events:{},
    digests:true,cards:false,sound:false,quiet:true,quiet_silent:true};
  assert.match(report(base),/сводки/);
  assert.match(report(base),/Тихие часы: без звука/);
  assert.match(report({...base,digests:false}),/только по запросу/);
  assert.match(report({...base,connected:false}),/нет привязки/);
  assert.match(report({...base,enabled:false}),/на паузе/);
  assert.match(report({...base,last:{state:'refused'}}),/отклонено/);
  assert.match(report({...base,request:{kind:'binding',state:'unconfirmed'}}),/не подтвердил привязку/);
  assert.match(report({...base,last:{state:'',category:'chat_muted'}}),/отключено для диалога/);
  assert.match(report({...base,last:{state:'',category:'deferred'}}),/ждёт окончания тихих часов/);
  assert.match(report({...base,last:{state:'',category:'manual'}}),/только по запросу/);
  assert.match(report({...base,last:{state:'unknown'}}),/не подтверждено/);
  assert.match(report({...base,last:{state:'retry'}}),/повтор запланирован/);
});

test('Inbox cooldown updates locally, survives delayed timers and never enables a button early',()=>{
  const source=fs.readFileSync(path.join(root,'assets/miniapp-inbox.js'),'utf8');
  const functions=source.slice(source.indexOf('  function viewSignature('),source.indexOf('  function field('));
  let now=100,pending=null;
  const wait={isConnected:true,textContent:''};
  const context=vm.createContext({document:{hidden:false},root:{querySelector:s=>s==='.xi-wait'?wait:null},
    performance:{now:()=>now},setTimeout:(fn,delay)=>{assert.equal(delay,1000);pending=fn;return fn;},
    clearTimeout:fn=>{if(fn===pending)pending=null;}});
  vm.runInContext(functions,context);
  const tick=elapsed=>{now+=elapsed;const fn=pending;pending=null;fn();};
  const a={request:{state:'sent',cooldown:5}};
  context.countdown(a);
  tick(1020);
  assert.match(wait.textContent,/4 с/);
  tick(2100);
  assert.match(wait.textContent,/2 с/);
  tick(2500);
  assert.match(wait.textContent,/Проверяем/);
  assert.equal(pending,null);
  assert.equal(a.request.cooldown,5);
  context.countdown(a);
  context.countdown({request:{state:'sending',cooldown:5}});
  assert.equal(pending,null);
  context.countdown(a);
  context.document.hidden=true;
  tick(1000);
  assert.equal(pending,null);
  context.document.hidden=false;
  context.countdown(a);
  wait.isConnected=false;
  tick(1000);
  assert.equal(pending,null);
});

test('Inbox clocks never replace pending buttons; completion, lock expiry and new deletions do',()=>{
  const inboxSource=fs.readFileSync(path.join(root,'assets/miniapp-inbox.js'),'utf8');
  const functions=inboxSource.slice(inboxSource.indexOf('  function viewSignature('),inboxSource.indexOf('  function field('));
  const lag={},wait={};
  const context=vm.createContext({root:{querySelector:s=>s==='.xi-lag'?lag:wait}});
  vm.runInContext(functions,context);
  const a={lag:5,request:{state:'queued',cooldown:60},last:{version:1}};
  const b={lag:8,request:{state:'queued',cooldown:57},last:{version:1}};
  const completed={...b,request:{state:'sent',cooldown:53}};
  const ready={...completed,request:{state:'sent',cooldown:0}};
  const key=context.viewSignature;
  assert.equal(key(a),key(b));
  assert.notEqual(key(b),key(completed));
  assert.notEqual(key(completed),key(ready));
  assert.notEqual(key(a),key({...a,last:{version:2}}));
  context.refreshClocks(b);
  assert.equal(lag.textContent,'8 с назад');
  assert.equal(wait.textContent,'');
  context.refreshClocks(completed);
  assert.match(wait.textContent,/53 с/);
  context.refreshClocks(ready);
  assert.equal(wait.textContent,'');
  assert.match(inboxSource,/else refreshClocks\(data\)/);
});

test('PC pairing offers one JSON profile, a separate code, and forgets expired or superseded data',async()=>{
  const $=elements(), events={}, copies=[], notices=[], cancelled=[], state={};
  const key={kty:'EC',crv:'P-256',x:'test-x',y:'test-y'};
  const profile={format:'xass-connect',version:1,server_url:origin,pair_code:'AB34-CD56',
    expires_at:new Date(Date.now()+60_000).toISOString(),source_name:'',auto_update:true,e2e_public_jwk:key};
  const response={ok:true,connection:{...profile,extra:'ignored',e2e_public_jwk:{...key,d:'private-test'}},
    code:profile.pair_code,qr_svg:'<svg/>'};
  let timer,clicked;
  $('monitorPair').addEventListener=(name,fn)=>{clicked=fn;};
  Object.assign($('pairQr'),{classList:{add(){},remove(){}},dataset:{},removeAttribute(k){delete this[k];}});
  const target={addEventListener:(name,fn)=>{events[name]=fn;}};
  const context=vm.createContext({$,demo:false,state,document:target,window:target,location:{origin},
    XassE2E:{ensureOwnerKeys:async()=>({publicJwk:key})},
    URL:{createObjectURL:()=> 'blob:test',revokeObjectURL:u=>cancelled.push(u)},Blob,
    setTimeout(fn){timer=fn;return 5;},clearTimeout(){},
    copyText:async text=>{copies.push(text);},toast:s=>notices.push(s),api:async()=>({data:response})});
  vm.runInContext(pageFunction('let pairEpoch=',"\n$('downloadInstallerBtn').onclick"),context);
  await $('pairBtn').onclick();
  await $('copyPairBtn').onclick();
  await $('copyPcCodeBtn').onclick();
  assert.deepEqual(JSON.parse(copies[0]),profile);
  assert.equal(copies[1],profile.pair_code);
  assert.equal($('monitorPair').disabled,false);
  assert.equal(context.checkedPcProfile({...response,connection:{...profile,server_url:'https://other.invalid'}},key),null);
  assert.equal(context.checkedPcProfile(response,{...key,x:'elsewhere'}),null);
  assert.equal(context.checkedPcProfile({...response,connection:{...profile,expires_at:'2000-01-01'}},key),null);
  state.connection.expires_at='2000-01-01';
  timer();
  assert.equal(state.connection,null);
  assert.equal($('pairQr').src,undefined);
  assert.deepEqual(cancelled,['blob:test']);
  await $('copyPairBtn').onclick();
  assert.equal(copies.length,2);
  await $('pairBtn').onclick();
  clicked();
  assert.equal(state.connection,null);
  assert.equal($('pairCode').textContent,'');
  const pending=$('pairBtn').onclick();
  events['xass:logout']();
  await pending;
  assert.equal(state.connection,null);
  assert.equal($('pairBtn').disabled,false);
  assert.equal($('monitorPair').disabled,false);
});

test('Telegram shortcuts open only once and do not hijack later refreshes', async () => {
  for (const [view, expected] of [['archive', ['tools']], ['music', ['music']], ['bad', []]]) {
    const {requests, views, load} = homeDevicesPage('?view='+view);
    for (let i=0; i<2; i++) {
      const task = load();
      requests[i].resolve({status:200, data:{ok:true,sources:[]}});
      await task;
    }
    assert.deepEqual(views,expected);
  }
});

test('home devices distinguishes loading, empty and populated bootstrap responses', async () => {
  const {$, requests, load} = homeDevicesPage();
  const first = load();
  assert.equal($('loader').style.display, 'flex');
  assert.equal($('homeDevices')['aria-busy'], 'true');
  assert.match($('homeDevicesStatus').textContent, /Загружаем/);
  assert.equal(load(), first);
  assert.equal(requests.length, 1);
  requests[0].resolve({status: 200, data: {ok: true, sources: []}});
  await first;
  assert.equal($('homeDevices')['aria-busy'], 'false');
  assert.equal($('homeDevices').hidden, true);
  assert.match($('homeDevicesStatus').textContent, /Устройств пока нет/);
  assert.equal($('homeDevicesRetry').hidden, true);

  const next = load();
  requests[1].resolve({status: 200, data: {ok: true, sources: [{source_name: 'Test PC'}]}});
  await next;
  assert.equal($('homeDevices').hidden, false);
  assert.equal($('homeDevicesStatus').textContent, '');
});

test('failed device refresh hides stale rows and retries the same request once', async () => {
  const {$, requests, load} = homeDevicesPage();
  const first = load();
  const populated = {status: 200, data: {ok: true, sources: [{source_name: 'Test PC'}]}};
  requests[0].resolve(populated);
  await first;

  const refresh = load();
  assert.equal($('homeDevices').hidden, false);
  assert.match($('homeDevicesStatus').textContent, /Обновляем/);
  requests[1].reject(new Error('offline'));
  await refresh;
  assert.equal($('app').hidden, false);
  assert.equal($('homeDevices').hidden, true);
  assert.equal($('homeDevices')['aria-busy'], 'false');
  assert.match($('homeDevicesStatus').textContent, /Не удалось/);
  assert.equal($('homeDevicesRetry').hidden, false);

  const retry = $('homeDevicesRetry').onclick();
  assert.equal(load(), retry);
  assert.equal(requests.length, 3);
  assert.equal($('homeDevicesRetry').hidden, true);
  requests[2].resolve(populated);
  await retry;
  assert.equal($('homeDevices').hidden, false);
  assert.equal($('homeDevicesStatus').textContent, '');

  const denied = load();
  requests[3].resolve({status: 403, data: {ok: false}});
  await denied;
  assert.equal($('headStatus').textContent, 'Нет доступа');
  assert.equal($('homeDevices').hidden, true);
});

test('initial bootstrap distinguishes service failure from denied access', async () => {
  for (const [status, title] of [[503, 'Не удалось загрузить главную'], [401, 'Нет доступа'], [403, 'Нет доступа']]) {
    const {$, requests, events, load} = homeDevicesPage();
    const pending = load();
    requests[0].resolve({status, data: {ok: false, detail: 'test response'}});
    await pending;
    assert.deepEqual(events, status === 503 ? [] : ['xass:logout']);
    assert.equal($('app').hidden, true);
    assert.equal($('deny').style.display, 'block');
    assert.equal($('denyTitle').textContent, title);
    assert.equal($('loader').style.display, 'none');
  }
});

test('Synology does not start the Git server updater', async () => {
  const state={boot:{archive:{mode:'synology'}}};
  let requests=0;
  const context = vm.createContext({$:elements(), state, api: async () => {requests++;}});
  vm.runInContext(pageFunction('async function loadUpdateStatus()', "\n$('checkUpdateBtn').onclick"), context);
  await context.loadUpdateStatus();
  assert.equal(requests,0);
});

test('update status shows Git and authorization failures instead of success', async () => {
  for (const response of [
    {status: 200, data: {ok: true, has_updates: false, errors: ['git fetch failed']}},
    {status: 401, data: {detail: 'Session expired'}}
  ]) {
    const $ = elements();
    const context = vm.createContext({$, state:{}, api: async () => response});
    vm.runInContext(pageFunction('async function loadUpdateStatus()', "\n$('checkUpdateBtn').onclick"), context);
    await context.loadUpdateStatus();
    assert.match($('updateResult').textContent, /Не удалось проверить обновление/);
    assert.equal($('runUpdateBtn').disabled, true);
    assert.equal($('checkUpdateBtn').disabled, false);
  }
});

test('valid update status enables installation only when an update exists', async () => {
  for (const has_updates of [false, true]) {
    const $ = elements();
    const context = vm.createContext({$, state:{}, api: async () => ({status: 200, data: {ok: true, has_updates, errors: [], commits: [{}]}})});
    vm.runInContext(pageFunction('async function loadUpdateStatus()', "\n$('checkUpdateBtn').onclick"), context);
    await context.loadUpdateStatus();
    assert.equal($('runUpdateBtn').disabled, !has_updates);
    assert.doesNotMatch($('updateResult').textContent, /Не удалось/);
  }
});

test('server update result distinguishes Git identity from Windows client updates', async () => {
  const $ = elements();
  const context = vm.createContext({$, state:{}, api: async () => ({status: 200, data: {
    ok: true, has_updates: false, errors: [], branch: 'main',
    current: {short_hash: '28a1bd0'}, remote: {short_hash: '28a1bd0'}
  }})});
  vm.runInContext(pageFunction('async function loadUpdateStatus()', "\n$('checkUpdateBtn').onclick"), context);
  await context.loadUpdateStatus();
  assert.match($('updateResult').textContent, /Сервер: новых обновлений нет/);
  assert.match($('updateResult').textContent, /main.*установлен 28a1bd0.*origin 28a1bd0/);
  assert.match($('updateResult').textContent, /Windows-приложение обновляется отдельно/);
  assert.equal($('runUpdateBtn').disabled, true);
});

test('worker activation never reloads a login or unsaved form automatically', async () => {
  for (const controlled of [false, true]) {
    const $ = elements(), messages = [], handlers = {};
    let reloads = 0, options;
    const context = vm.createContext({
      $, console, state: {profileDirty: true}, toast: message => messages.push(message),
      document: {createElement: () => $('reloadPwaBtn')},
      location: {reload() { reloads++; }},
      ask(_message, callback) { callback(false); },
      setInterval() {}, setTimeout(callback) { callback(); },
      navigator: {serviceWorker: {
        controller: controlled ? {} : null,
        addEventListener(name, handler) { handlers[name] = handler; },
        async register(_url, opts) { options = opts; return {update: async () => {}}; }
      }}
    });
    vm.runInContext(pageFunction('function setupServiceWorker()', '\nsetupServiceWorker();'), context);
    context.setupServiceWorker();
    handlers.message({data: {type: 'XASS_SW_UPDATED', cache: 'new-cache'}});
    assert.equal(reloads, 0);
    assert.equal($('reloadPwaBtn').hidden, !controlled);
    assert.equal(options.updateViaCache, 'none');
    $('reloadPwaBtn').onclick();
    assert.equal(reloads, 0, 'cancelled confirmation preserves unsaved changes');
  }
});

test('cancelled passkey registration gives feedback and does not submit an empty key', async () => {
  const $ = elements(), messages = [], requests = [];
  const context = vm.createContext({
    $, toast: message => messages.push(message),
    window: {isSecureContext: true, PublicKeyCredential: {}},
    navigator: {credentials: {async create() { const error = new Error(); error.name = 'NotAllowedError'; throw error; }}},
    prepareCredentialOptions: options => options,
    async pwaApi(route) { requests.push(route); return {status: 200, data: {ok: true, options: {}}}; }
  });
  vm.runInContext(pageFunction('function passkeyErrorMessage(', "\n$('registerPasskeyBtn').onclick"), context);
  await context.registerPasskey();
  assert.match(messages.at(-1), /Проверка отменена/);
  assert.deepEqual(requests, ['passkeys/register/options']);
  assert.equal($('registerPasskeyBtn').disabled, false);
});

test('inline and external application scripts are syntactically valid', () => {
  for (const match of pageSource.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)) new vm.Script(match[1]);
  for (const match of pageSource.matchAll(/<script\b[^>]*src="(\/assets\/[^\"]+\.js)(?:\?[^\"]*)?"/g)) {
    new vm.Script(fs.readFileSync(path.join(root, match[1]), 'utf8'));
  }
});

test('shell cache includes the security-updated control client and current music assets', async () => {
  const h = workerHarness();
  await h.install();
  assert.deepEqual(await h.caches.keys(), ['xass-shell-v22-inbox-6']);
  const studio = ['archive.css','archive.js','studio.css','studio.js','inbox.css','inbox.js','pair.js','xaips.js','channel.js','transfer.js','link.js','screen.js','models.js','presentation.js'];
  for (const asset of studio) {
    const version=asset.startsWith('inbox.')?'0227':['presentation.js','studio.css'].includes(asset)?'0226':/^(pair|studio|channel|link|xaips)\./.test(asset)?'0223':asset.startsWith('archive.')?'0221':'0220';
    const url = '/assets/miniapp-' + asset + '?v=' + version;
    assert(pageSource.includes('"' + url + '"'), 'studio asset not linked: ' + asset);
    assert.equal(await (await h.caches.match(url)).text(), 'cached:' + url);
  }
  for (const extension of ['css', 'js']) {
    const music = `/assets/miniapp-music.${extension}?v=${extension === 'js' ? '0226' : '0170'}`;
    assert(pageSource.includes('"' + music + '"'), 'page must request the new music release');
    assert.equal(await (await h.caches.match(music)).text(), 'cached:' + music);
    const old = `/assets/miniapp-music.${extension}?v=0160`;
    assert(!pageSource.includes(old));
    assert.equal(await h.caches.match(old), undefined);
    const controlVersion = extension === 'js' ? '0226' : '0160';
    const control = `/assets/miniapp-control-center.${extension}?v=${controlVersion}`;
    assert(pageSource.includes('"' + control + '"'));
    assert.equal(await (await h.caches.match(control)).text(), 'cached:' + control);
  }
  assert(!pageSource.includes('/assets/miniapp-control-center.js?v=0160'));
  assert.equal(await h.caches.match('/assets/miniapp-control-center.js?v=0160'), undefined);
});

test('privacy-sensitive PC reads and uploads carry a bound fresh action proof', () => {
  const controlSource = fs.readFileSync(path.join(root, 'assets', 'miniapp-control-center.js'), 'utf8');
  const dangerous = controlSource.slice(controlSource.indexOf('const DANGEROUS'), controlSource.indexOf('const pendingCommands'));
  for (const command of ['screenshot', 'file_download', 'clipboard_get']) assert(dangerous.includes("'" + command + "'"));
  assert.match(controlSource, /X\.agentActionBinding\(source, command, payload\)/);
  assert.match(controlSource, /X\.passkeyAction\('agent:' \+ command \+ ':' \+ source, binding\)/);

  const upload = controlSource.slice(controlSource.indexOf('async function uploadFile('), controlSource.indexOf('\n  function renderClipboardPanel'));
  const proof = upload.indexOf("X.passkeyAction('agent:file_upload:' + source, binding)");
  const read = upload.indexOf('file.arrayBuffer()');
  assert(proof >= 0 && read > proof, 'approval must happen before reading the selected file');
  assert.match(upload, /'X-XASS-Action-Proof': proof/);
  assert.match(pageSource, /command==='file_upload'\)payload\.filename=workspaceFilename/);
});
