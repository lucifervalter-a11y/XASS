const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function screen(owner = true) {
  const handlers = {}, calls = [], opens = [], cache = new Map();
  class Element {
    constructor(tag) {
      this.tag = tag;
      this.children = [];
      this.dataset = {};
      this.textContent = '';
      this.classList = {contains: name => name === 'on', toggle() {}};
    }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute() {}
    querySelectorAll() { return []; }
    closest() { return this; }
    flat() { return [this, ...this.children.flatMap(n => n.flat())]; }
    labels() { return this.flat().map(n => n.textContent).filter(Boolean); }
  }
  function id(key) {
    if (!cache.has(key)) cache.set(key, new Element('div'));
    return cache.get(key);
  }
  function on(event, handler) { (handlers[event] ||= []).push(handler); }
  const XASS = {
    state: {owner, boot:{user:{}, archive:{mode:'synology'}}},
    api: name => new Promise(resolve => calls.push({name, resolve})),
  };
  const doc = {getElementById:id, body:id('body'), querySelectorAll:() => [],
    querySelector: key => key === '.view.on' ? {id:'view-tools'} : id(key),
    createElement: tag => new Element(tag), addEventListener:on};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../assets/miniapp-studio.js'),'utf8'), {
    document: doc, window: {XASS, XASSArchive:{openChanges:(...args)=>opens.push(args)}},
    MutationObserver: class {observe() {}}, matchMedia: () => ({addEventListener() {}}),
    addEventListener:on
  });
  async function answer(counters, linked=[], position=0) {
    const {name, resolve} = calls[position];
    assert.equal(name, 'server/overview');
    resolve({data: {ok:true, personal:{connected:true, saving:true, notify:true,cards:true},
      worker:{available:true,state:'online',counters}, archive:{deleted:2}, linked, integrations:{}}});
    await new Promise(resolve => setImmediate(resolve));
  }
  return {calls, opens, desk:id('nasDesk'), answer, emit:event=>handlers[event].forEach(fn=>fn())};
}

test('server panel distinguishes an owner confirmation from aggregated rejected events', async () => {
  const ui = screen();
  await ui.answer({archived:9, owner_saved:3, owner_binding_confirmed:1,
    skip_connection:7, skip_connection_ungranted:6, skip_connection_identity:1, private_value:'hidden-token'});
  const labels=ui.desk.labels();
  for (const [label, value] of [['Последняя проверка связи','Подтверждена Telegram'],
    ['Сохранено в основном аккаунте','3'], ['Без разрешения владельца','6'],
    ['Данные владельца не совпали','1'], ['Пропущено без привязки','7']]) {
    assert.equal(labels[labels.indexOf(label)+1], value);
  }
  assert.ok(!labels.includes('hidden-token') && !labels.includes('Все мои аккаунты'));
  ui.emit('xass:panel');
  await ui.answer({archived:9, owner_binding_confirmed:0, owner_check_unavailable:1}, [], 1);
  assert.ok(ui.desk.labels().includes('Ответ не получен'));
  assert.ok(ui.desk.labels().includes('Нет разбивки по аккаунтам'));
});

test('server panel opens only explicit change filters, and logout wins over stale requests', async () => {
  const ui = screen();
  await ui.answer({}, [17]);
  const select=ui.desk.flat().find(n=>n.tag==='select');
  assert.deepEqual(select.children.map(n=>n.value), ['0','-1','17']);
  select.value='-1'; ui.desk.flat().find(n=>n.textContent==='Удалённые').onclick();
  select.value='17'; ui.desk.flat().find(n=>n.textContent==='Правки').onclick();
  assert.deepEqual(ui.opens,[[-1,'delete'],[17,'edit']]);
  ui.emit('xass:panel');
  ui.emit('xass:logout');
  await ui.answer({}, [17], 1);
  assert.equal(ui.desk.children.length,0);
  assert.equal(screen(false).calls.length,0);
});
