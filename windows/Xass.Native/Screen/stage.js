/* This local document has no agent credentials or arbitrary host functions. */
(()=>{
  'use strict';
  const $=id=>document.getElementById(id);
  const post=value=>window.chrome.webview.postMessage(value);
  let asked=false;
  const report=text=>{ $('info').textContent=text; };
  const display=state=>{
    const incoming=state&&!state.presenter&&!state.accepted;
    $('watch').hidden=!incoming;
    $('stop').hidden=!state;
    $('stop').textContent=incoming?'Отклонить':'Остановить';
    $('preview').hidden=!state?.stream;
    $('preview').srcObject=state?.stream||null;
    $('present').hidden=!!state||!XassScreen.canShare;
    $('ask').hidden=!!state;
    report(!state?'Экран не передаётся':incoming?'Вам предлагают посмотреть экран':
      state.connected?(state.presenter?'Вы показываете окно':'Экран второго устройства'):
      state.presenter?'Ждём разрешения на просмотр…':'Подключение…');
    post({view:state?'expanded':'idle'});
  };
  const screen=new XassScreen(async packet=>post({signal:packet}),display,report);
  window.chrome.webview.addEventListener('message',event=>{
    const signal=event.data;
    if(signal?.type==='screen-request'){
      if(!screen.live && XassScreen.canShare){
        report('Второе устройство просит показать экран. Выберите окно, только если согласны.');
        $('present').focus();
      }else if(!XassScreen.canShare)post({signal:{type:'screen-end',id:signal.id}});
      return;
    }
    if(signal?.type==='screen-end'&&!screen.live && asked){
      report('Показ не начат.');asked=false;
    }
    screen.receive(signal);
  });
  $('ask').onclick=()=>{
    if(screen.live)return;
    const id=XAIPS.encode(crypto.getRandomValues(new Uint8Array(16)));
    post({signal:{type:'screen-request',id}});asked=true;
    report('Запрос отправлен. Ждём выбора окна на втором устройстве.');
    $('ask').disabled=true;setTimeout(()=>{$('ask').disabled=false;},10000);
  };
  $('present').onclick=()=>screen.present();
  $('watch').onclick=()=>screen.watch();
  $('stop').onclick=()=>screen.end();
  window.addEventListener('pagehide',()=>screen.end(false));
  document.addEventListener('visibilitychange',()=>{if(document.hidden)screen.end();});
  display(null);
  post({view:'ready'});
})();
