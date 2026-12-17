const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const source = fs.readFileSync(path.join(__dirname,'../assets/miniapp-music.js'),'utf8');

function runtime(api, options={}) {
  const nodes=new Map(),events={},requests=[],toasts=[],intervals=[];let transferCount=0,serverSession={share_site:false};
  function node(id='') {return {id,innerHTML:'',textContent:'',value:0,hidden:false,dataset:{},paused:true,currentTime:0,style:{setProperty(){}},classList:{toggle(){},contains(){return false;}},handlers:{},addEventListener(name,fn){this.handlers[name]=fn;},setAttribute(){},removeAttribute(name){delete this[name];},append(){},remove(){},focus(){},click(){},close(){this.open=false;},showModal(){this.open=true;},querySelector(){return node();},querySelectorAll(){return[];},play(){this.paused=false;return Promise.resolve();},pause(){this.paused=true;},load(){}};}
  const get=id=>{if(!nodes.has(id))nodes.set(id,node(id));return nodes.get(id);};
  const X={state:{boot:{}},esc:value=>String(value??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x])),toast:value=>toasts.push(value),ask:(_message,done)=>done(false),api:async(p,o)=>{
    requests.push({path:p,...o});let result=api?await api(p,o):undefined;
    if(result===undefined){
      if(p==='music/transfers'&&o.method==='POST'){
        serverSession={...serverSession,...o.body,position:o.body.position??serverSession.position??0,state:o.body.autoplay?'loading':'paused'};
        result={status:200,data:{ok:true,status:'ready',transfer_id:String(++transferCount).padStart(32,'0'),session:{...serverSession}}};
      }else if(p==='music/session'&&o.method==='GET')result={status:200,data:{ok:true,session:{...serverSession}}};
      else if(p.endsWith('/ticket'))result={status:200,data:{ok:true,path:`/api/music/tracks/${p.split('/')[2]}/stream?ticket=qa-ticket`}};
      else if(p==='music/control'&&o.method==='POST')result={status:200,data:{ok:true,command_id:1}};
      else if(p==='music/control/1')result={status:200,data:{ok:true,status:'completed',result:{ok:true,details:{outputs:[]}}}};
      else result={status:200,data:{ok:true}};
    }
    if(p==='music/session'&&o.method==='POST'&&result.status>=200&&result.status<300&&result.data?.ok)serverSession={...serverSession,...o.body};
    return result;
  }};
  const window={XASS:X,addEventListener:(name,fn)=>{events[name]=fn;}};
  const audio=get('audio');audio.volume=1;
  if(options.locked)Object.defineProperty(audio,'volume',{get:()=>1,set(){}});
  const document={getElementById:get,createElement:tag=>get(tag==='audio'?'audio':tag),body:node('body'),addEventListener(k,fn){events[k]=fn;},querySelectorAll(){return[];}};
  const context=vm.createContext({window,document,navigator:{userAgent:'QA'},location:{origin:'https://xass.example'},crypto:webcrypto,URL,URLSearchParams,FormData,Uint8Array,Promise,Number,Math,Date,setInterval(fn){intervals.push(fn);},setTimeout:options.fastTimers?(fn,ms)=>setTimeout(fn,Math.min(ms,10)):setTimeout,clearTimeout,btoa:raw=>Buffer.from(raw,'latin1').toString('base64')});
  vm.runInContext(source,context);
  return{music:X.music,document,X,window,nodes,events,requests,toasts,intervals};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));

test('recovered tracks compare the file locally; matching size is not proof and no name or bytes leave the device',async()=>{
  const data = new TextEncoder().encode('fake local sample');
  const digest = Buffer.from(await webcrypto.subtle.digest('SHA-256',data)).toString('hex');
  const r = runtime(()=>({status:200,data:{ok:true,size:data.length,sha256:digest}}));
  const track={id:7,title:'Восстановлено с ПК',artist:'',size:data.length};
  const source={size:data.length,name:'Группа_—_Название.mp3',arrayBuffer:async()=>data.buffer};
  const result=await r.music.localNames(track,source);
  assert.equal(result.title,'Название');assert.equal(result.artist,'Группа');
  assert.equal(track.title,'Восстановлено с ПК','a match only populates a preview');
  await assert.rejects(r.music.localNames(track,{...source,arrayBuffer:async()=>new Uint8Array(data.length).buffer}),/Другой файл/);
  await assert.rejects(r.music.localNames(track,{...source,name:'Восстановлено с ПК.mp3'}),/не содержит/);
  await assert.rejects(r.music.localNames(track,{...source,size:2}),/Размер/);
  await assert.rejects(r.music.localNames({...track,size:1e9},{...source,size:1e9}),/64 МБ/);
  assert.equal(r.requests.length,3);
  assert(r.requests.every(q=>q.path==='music/tracks/7/local-match'&&q.method==='GET'&&!q.body));
  assert.equal(JSON.stringify(r.requests).includes('Группа'),false);
});

test('media URL accepts only exact ticketed library paths, never arbitrary origins or extra parameters',()=>{
  const {music}=runtime();const url=new URL(music.mediaUrl('/api/music/tracks/42/stream?ticket=opaque-test_ticket.abc'));
  assert.equal(url.origin,'https://xass.example');assert.equal(url.pathname,'/proxy.php');assert.equal(url.searchParams.get('_media'),'1');
  for(const unsafe of ['https://evil.example/audio.mp3','//evil.example','/api/mini/files','/api/music/tracks/42/stream?ticket=x&url=evil','/api/music/tracks/42/stream?ticket=x#fragment','/api/music/tracks/42/../stream?ticket=x'])assert.throws(()=>music.mediaUrl(unsafe));
});

test('chunk encoder round trips the full 512KiB payload without unsafe argument expansion',()=>{
  const {music}=runtime(),bytes=Uint8Array.from({length:512*1024},(_,i)=>i%256);
  assert.deepEqual(Buffer.from(music.base64(bytes.buffer),'base64'),Buffer.from(bytes));
});

test('library filtering and playlist order use actual metadata with escaped rendering',()=>{
  const {music,nodes}=runtime();music.state.tracks=[{id:1,title:'<script>first</script>',artist:'Alice',duration:62,favorite:true},{id:2,title:'Second',artist:'Bob',duration:75}];
  music.renderLibrary();assert.match(nodes.get('xmTracks').innerHTML,/&lt;script&gt;/);assert(!nodes.get('xmTracks').innerHTML.includes('<script>'));
  music.state.filter='favorites';music.renderLibrary();assert(!nodes.get('xmTracks').innerHTML.includes('Second'));
  music.state.filter='all';music.state.query='BOB';music.renderLibrary();assert(nodes.get('xmTracks').innerHTML.includes('Second'));assert(!nodes.get('xmTracks').innerHTML.includes('first'));
  music.state.query='';music.state.playlists=[{id:9,name:'Order',track_ids:[2,1]}];music.state.playlist=9;music.renderLibrary();const html=nodes.get('xmTracks').innerHTML;assert(html.indexOf('Second')<html.indexOf('first'));
});

test('cancelled delete confirmation never issues DELETE',async()=>{
  const {nodes,requests,music}=runtime();music.state.tracks=[{id:1,title:'Owned file'}];
  nodes.get('xassMusic').handlers.click({target:{closest:()=>({dataset:{xm:'delete-track',id:'1'}})}});await tick();
  assert.equal(requests.length,0);
});

test('unsupported Windows formats are refused before any API or player action',async()=>{
  const {music,requests}=runtime();music.state.device='agent:PC';
  await assert.rejects(music.play({id:1,title:'AAC',mime:'audio/mp4'}),/MP3/);
  await assert.rejects(music.play({id:2,title:'Opus',pc_supported:false}),/MP3/);
  assert.equal(requests.length,0);
});

test('rapid track changes serialize acknowledged transfers and cannot start an old ticket',async()=>{
  let finishFirst;let transferCount=0,firstBody;
  const r=runtime(async(p,o)=>{
    if(p==='music/transfers'&&o.method==='POST'&&++transferCount===1){firstBody=o.body;await new Promise(resolve=>{finishFirst=resolve;});return{status:200,data:{ok:true,status:'ready',transfer_id:'1'.repeat(32),session:{...firstBody,state:'loading',position:0,share_site:false}}};}
  });
  const one={id:1,title:'One',duration:10},two={id:2,title:'Two',duration:10};r.music.state.tracks=[one,two];
  const first=r.music.play(one);await tick();const second=r.music.play(two);await tick();assert.equal(transferCount,1);
  finishFirst();await Promise.all([first,second]);
  const tickets=r.requests.filter(q=>q.path.endsWith('/ticket'));assert.deepEqual(tickets.map(q=>q.path),['music/tracks/2/ticket']);assert.equal(transferCount,2);assert.equal(r.music.state.current.id,2);
  const between=r.requests.find(q=>q.path==='music/session');assert.equal(between.body.track_id,1);assert.equal(between.body.state,'paused');assert.equal(between.body.takeover,false);
  assert(r.requests.every(q=>q.body?.takeover!==true));
});

test('legacy native download and playback events update the web compatibility listener',()=>{
  const r=runtime();r.music.state.tracks=[{id:1,title:'One',duration:10},{id:2,title:'Two',duration:20}];r.music.state.current=r.music.state.tracks[0];
  const event=r.events['xass:native-audio'];assert.equal(typeof event,'function');
  // Old installed shells can still use the web compatibility listener.
  // Current iOS uses SwiftUI/OwnerAPI and contains no JavaScript emitter.
  r.window.dispatchEvent=e=>r.events[e.type]?.(e);
  const send=detail=>r.window.dispatchEvent({type:'xass:native-audio',detail});
  send({action:'download',trackId:1,downloaded:true});assert(r.music.state.downloads.has(1));
  send({trackId:2,state:'playing',position:4,duration:20});assert.equal(r.music.state.current.id,2);assert.equal(r.music.state.position,4);assert.equal(r.nodes.get('xmPlayerTitle').textContent,'Two');
});

test('an unresolved media play promise times out and restores an actionable error state',async()=>{
  const r=runtime(undefined,{fastTimers:true});
  r.nodes.get('audio').play=()=>new Promise(()=>{});const track={id:1,title:'Silent fixture',duration:10};r.music.state.tracks=[track];
  await assert.rejects(r.music.play(track),/Браузер не запустил/);assert.equal(r.music.state.state,'error');assert.match(r.nodes.get('xmPlayerStatus').textContent,/Повторите/);
});

test('native bridge sends session and a bounded queue containing tracks beyond the first 200',async()=>{
  const r=runtime();
  const commands=[];r.window.XASS_NATIVE_AUDIO=true;r.window.webkit={messageHandlers:{xassAudio:{postMessage:message=>commands.push(message)}}};
  r.music.state.tracks=Array.from({length:300},(_,i)=>({id:i+1,title:'Трек '+(i+1),artist:'Исполнитель',duration:100}));r.music.state.queue=r.music.state.tracks.map(t=>t.id);
  await r.music.play(r.music.state.tracks[249],{keepQueue:true});const sent=commands.find(c=>c.action==='play');
  assert.equal(sent.queue.length,200);assert(sent.queue.some(t=>t.trackId===250));assert(sent.queue.some(t=>t.trackId===249));assert.equal(sent.session.track_id,250);assert(sent.session.session_key.length>=16);assert.equal(sent.repeat,'off');
  const swift=fs.readFileSync(path.join(__dirname,'../ios/Sources/AudioController.swift'),'utf8');
  for(const action of ['play','pause','resume','stop','seek','volume','download','downloads','route','session','queue','next','previous'])assert(swift.includes('"'+action+'"'),'native action contract: '+action);
});

test('playback timeout is bounded and there is no repeated PC status command in the timer',()=>{
  assert.match(source,/function startBrowserAudio\(/);assert.match(source,/12000\)/);
  assert.match(source,/request\('players'\)/);assert(!/control\('status'/.test(source));
});

test('site sharing stays confirmed OFF on 503 and never tells native to publish speculatively',async()=>{
  let finish;const commands=[];
  const r=runtime(()=>new Promise(resolve=>{finish=resolve;}));
  r.window.XASS_NATIVE_AUDIO=true;r.window.webkit={messageHandlers:{xassAudio:{postMessage:message=>commands.push(message)}}};
  r.music.state.current={id:1,title:'Fixture',duration:10};r.music.state.sessionOwned=true;
  const input=r.nodes.get('xmShareSite');input.checked=true;const changed=input.handlers.change();
  assert.equal(input.checked,false);assert.equal(input.disabled,true);assert.equal(r.music.state.shareSite,false);assert.equal(commands.length,0);
  r.events['xass:native-audio']({detail:{state:'paused',position:1,duration:10}});
  assert.equal(input.checked,false);assert.equal(input.disabled,true,'a playback render must not unlock the pending switch');
  finish({status:503,data:{detail:'Сервис временно недоступен'}});await changed;
  assert.equal(input.checked,false);assert.equal(input.disabled,false);assert.equal(r.music.state.shareSite,false);assert.equal(commands.length,0);
  assert.match(r.toasts.at(-1),/Не удалось изменить публикацию.*Сервис временно недоступен/);
  assert.equal(r.requests.length,1);assert.equal(r.requests[0].body.share_site,true);
});

test('network failure preserves confirmed ON when disabling and allows a later acknowledged retry',async()=>{
  let failing=true;const commands=[];
  const r=runtime(async()=>{if(failing)throw new Error('Network unavailable');return{status:200,data:{ok:true}};});
  r.window.XASS_NATIVE_AUDIO=true;r.window.webkit={messageHandlers:{xassAudio:{postMessage:message=>commands.push(message)}}};
  Object.assign(r.music.state,{current:{id:1,title:'Fixture'},sessionOwned:true,shareSite:true});
  const input=r.nodes.get('xmShareSite');input.checked=false;await input.handlers.change();
  assert.equal(input.checked,true);assert.equal(input.disabled,false);assert.equal(r.music.state.shareSite,true);assert.equal(commands.length,0);assert.match(r.toasts.at(-1),/Network unavailable/);
  failing=false;input.checked=false;await input.handlers.change();
  assert.equal(input.checked,false);assert.equal(input.disabled,false);assert.equal(r.music.state.shareSite,false);
  assert.equal(commands.length,1);assert.equal(commands[0].action,'session');assert.equal(commands[0].session.share_site,false);
});

test('a sharing write survives a background snapshot, ignores double-toggle and reaches the next track claim',async()=>{
  const pending=[];let inFlight=0,maxInFlight=0;
  const r=runtime(async(p,o)=>{
    if(p==='music/session'&&o.method==='POST'){
      inFlight++;maxInFlight=Math.max(maxInFlight,inFlight);
      await new Promise(resolve=>pending.push(resolve));inFlight--;
      return{status:200,data:{ok:true}};
    }
  });
  const one={id:1,title:'One',duration:10},two={id:2,title:'Two',duration:10};
  Object.assign(r.music.state,{current:one,tracks:[one,two],sessionOwned:true});
  r.nodes.get('audio').handlers.playing();
  const input=r.nodes.get('xmShareSite');input.checked=true;const changed=input.handlers.change();
  input.checked=true;await input.handlers.change();
  const nextTrack=r.music.play(two);
  assert.equal(r.requests.length,1);assert.equal(input.checked,false);assert.equal(input.disabled,true);
  pending.shift()();await tick();
  const sessions=()=>r.requests.filter(q=>q.path==='music/session');
  assert.equal(sessions().length,2);assert.equal(sessions()[1].body.share_site,true);assert.equal(sessions()[1].body.takeover,false);
  assert.equal(input.checked,false);assert.equal(r.music.state.shareSite,false);
  // The periodic snapshot must coalesce rather than overwrite the explicit write.
  r.music.state.lastPublish=0;
  await Promise.all([r.intervals[0](),r.intervals[0](),r.intervals[0]()]);
  assert.equal(sessions().length,2);
  pending.shift()();await changed;await tick();
  assert.equal(input.checked,true);assert.equal(sessions().length,3);
  assert.equal(sessions()[2].body.share_site,true,'the old local player pause must preserve the committed sharing value');
  assert.equal(sessions()[2].body.track_id,1);
  pending.shift()();await nextTrack;
  assert.equal(maxInFlight,1);assert.equal(sessions().length,3);assert.equal(r.music.state.current.id,2);
  assert.equal(r.music.state.shareSite,true,'transfer must retain the acknowledged sharing setting');
  assert.equal(r.requests.filter(q=>q.path==='music/transfers').length,1);assert.equal(input.disabled,false);
});

test('losing session ownership while waiting prevents the queued sharing write',async()=>{
  let finish;const r=runtime(()=>new Promise(resolve=>{finish=resolve;}));
  Object.assign(r.music.state,{current:{id:1,title:'Fixture'},sessionOwned:true});
  r.nodes.get('audio').handlers.playing();
  const input=r.nodes.get('xmShareSite');input.checked=true;const changed=input.handlers.change();
  finish({status:409,data:{detail:'Другое устройство'}});await changed;
  assert.equal(r.requests.length,1);assert.equal(r.music.state.sessionOwned,false);assert.equal(input.checked,false);assert.equal(input.disabled,false);
  assert.match(r.toasts.at(-1),/Управление изменилось/);
});

test('fullscreen player escapes retained view transforms and keeps its background and notices',()=>{
  const css=fs.readFileSync(path.join(__dirname,'../assets/miniapp-music.css'),'utf8');
  assert.match(css,/#view-music\{animation:none;transform:none\}/);
  assert.match(css,/\.xm-player\{height:max-content\}/);
  assert.match(css,/\.xm-player-open #toast\{z-index:140\}/);
});

test('a ready transfer for another session cannot fetch a ticket or play',async()=>{
  const r=runtime(async(p,o)=>p==='music/transfers'?{status:200,data:{ok:true,status:'ready',transfer_id:'1'.repeat(32),session:{...o.body,session_key:'another-player-key'}}}:undefined);
  await assert.rejects(r.music.play({id:1,title:'One',duration:10}),/Управление изменилось/);
  assert.equal(r.requests.filter(q=>q.path.endsWith('/ticket')).length,0);assert.equal(r.nodes.get('audio').paused,true);
  assert(r.requests.every(q=>q.body?.takeover!==true));
});

test('server transfer conflict stays actionable without legacy takeover fallback',async()=>{
  const r=runtime(async(p)=>p==='music/transfers'?{status:409,data:{detail:'Дождитесь завершения текущего переключения'}}:undefined);
  await assert.rejects(r.music.play({id:1,title:'One',duration:10}),/Дождитесь/);
  assert.equal(r.music.state.state,'error');assert.equal(r.music.state.sessionOwned,false);
  assert.equal(r.requests.length,1);assert.equal(r.nodes.get('audio').paused,true);
});

for (const waiting of [false, true]) test(`failed transfer receipt ${waiting ? 'after polling' : 'at start'} never starts another player`,async()=>{
  const id='a'.repeat(32),message='ПК не подтвердил запуск музыки';
  const r=runtime(async(p)=>{
    if(p==='music/transfers' || p==='music/transfers/'+id) return {status:200,data:{ok:true,
      status:waiting && p==='music/transfers'?'waiting':'failed',transfer_id:id,detail:message,error_code:'target_start_failed'}};
  },{fastTimers:true});
  await assert.rejects(r.music.play({id:1,title:'One',duration:90}),new RegExp(message));
  assert.equal(r.nodes.get('audio').paused,true);
  assert.equal(r.music.state.sessionOwned,false);
  assert(!r.requests.some(q=>q.path.endsWith('/ticket')));
});

test('switching a paused device preserves position and needs a real start before resume',async()=>{
  const r=runtime(),track={id:1,title:'One',duration:90,mime:'audio/mpeg'};
  Object.assign(r.music.state,{tracks:[track],current:track,device:'local',sessionOwned:true,state:'paused',position:33});r.nodes.get('audio').currentTime=33;
  await r.music.chooseDevice('agent:PC');
  assert.equal(r.music.state.device,'agent:PC');assert.equal(r.music.state.state,'paused');assert.equal(r.music.state.needsStart,true);
  const transfer=r.requests.find(q=>q.path==='music/transfers');assert.equal(transfer.body.autoplay,false);assert(!('position' in transfer.body));
  const pause=r.requests.find(q=>q.path==='music/session');assert.equal(pause.body.device,'local');assert.equal(pause.body.position,33);
  await r.music.toggle();assert.equal(r.music.state.needsStart,false);
  const transfers=r.requests.filter(q=>q.path==='music/transfers');assert.equal(transfers.length,2);assert.equal(transfers[1].body.autoplay,true);
  assert(!r.requests.some(q=>q.path==='music/control'&&q.body.action==='resume'));
});

test('waiting transfers are polled to ready before playback tickets',async()=>{
  let body;const r=runtime(async(p,o)=>{
    if(p==='music/transfers'){body=o.body;return{status:200,data:{ok:true,status:'waiting',transfer_id:'a'.repeat(32)}};}
    if(p==='music/transfers/'+'a'.repeat(32))return{status:200,data:{ok:true,status:'ready',transfer_id:'a'.repeat(32),session:{...body,state:'loading',position:17}}};
  },{fastTimers:true});
  await r.music.play({id:1,title:'One',duration:90});
  assert.equal(r.requests[1].path,'music/transfers/'+'a'.repeat(32));assert.equal(r.requests[2].path,'music/tracks/1/ticket');assert.equal(r.nodes.get('audio').currentTime,17);
});

test('logout invalidates a late transfer and prevents starting old audio',async()=>{
  let finish,body;const r=runtime(async(p,o)=>{
    if(p==='music/transfers'){body=o.body;await new Promise(resolve=>{finish=resolve;});return{status:200,data:{ok:true,status:'ready',session:{...body,state:'loading',position:0}}};}
  });
  const playing=r.music.play({id:1,title:'One',duration:90});await tick();
  r.nodes.get('logoutBtn').handlers.click();finish();await playing;
  assert.equal(r.music.state.sessionOwned,false);assert.equal(r.requests.filter(q=>q.path.endsWith('/ticket')).length,0);assert.equal(r.nodes.get('audio').paused,true);
});

test('large libraries send a bounded handoff queue containing the selected track in order',async()=>{
  const r=runtime();r.music.state.tracks=Array.from({length:3000},(_,i)=>({id:i+1,title:'Track '+(i+1),duration:10}));
  await r.music.play(r.music.state.tracks[2499]);
  const queue=r.requests.find(q=>q.path==='music/transfers').body.queue;
  assert.equal(queue.length,2000);assert(queue.includes(2500));assert(queue.includes(2499));assert.equal(queue.at(-1),3000);
  assert(queue.every((id,i)=>i===0||id===queue[i-1]+1));assert.equal(r.music.state.queue.length,3000);
});

test('PC ended snapshots are observational and server advancement does not trigger another transfer',async()=>{
  let player={track_id:1,state:'ended',position_sec:10,duration_sec:10};
  const r=runtime(async p=>p==='music/players'?{status:200,data:{ok:true,players:[{source_name:'PC',online:true,available:true,music_player:player}]}}:undefined);
  const one={id:1,title:'One',duration:10},two={id:2,title:'Two',duration:10};
  Object.assign(r.music.state,{tracks:[one,two],current:one,queue:[1,2],device:'agent:PC',state:'playing',sessionOwned:true,lastPublish:0});
  await r.intervals[0]();await tick();
  assert.equal(r.music.state.state,'ended');assert.equal(r.music.state.current.id,1);
  r.events.pagehide();assert.equal(r.music.state.state,'ended','pagehide must not use the idle browser audio for PC state');
  player={track_id:2,state:'playing',position_sec:1,duration_sec:10};await r.intervals[0]();await tick();
  assert.equal(r.music.state.current.id,2);assert.equal(r.music.state.state,'playing');
  assert.equal(r.nodes.get('xmPlayerTitle').textContent,'Two');
  assert(r.requests.every(q=>q.path==='music/players'&&q.method==='GET'),'no transfer, command or stale session write');
});

test('manual PC next and previous still acquire the selected track through a transfer',async()=>{
  const r=runtime(),one={id:1,title:'One',duration:10},two={id:2,title:'Two',duration:10};
  Object.assign(r.music.state,{tracks:[one,two],current:one,queue:[1,2],device:'agent:PC',state:'playing',sessionOwned:true});
  const press=name=>r.nodes.get('xassMusic').handlers.click({target:{closest:()=>({dataset:{xm:name}})}});
  press('next');await tick();await tick();assert.equal(r.music.state.current.id,2);
  press('prev');await tick();await tick();assert.equal(r.music.state.current.id,1);
  assert.deepEqual(r.requests.filter(q=>q.path==='music/transfers').map(q=>q.body.track_id),[2,1]);
  assert(!r.requests.some(q=>q.path==='music/session'));
});

test('browser ended still autoplays the next local track',async()=>{
  const r=runtime(),one={id:1,title:'One',duration:10},two={id:2,title:'Two',duration:10};
  Object.assign(r.music.state,{tracks:[one,two],current:one,queue:[1,2],device:'local',state:'playing',sessionOwned:true});
  r.nodes.get('audio').handlers.ended();await tick();await tick();
  assert.equal(r.music.state.current.id,2);assert.equal(r.requests.filter(q=>q.path==='music/transfers').length,1);
  assert(r.requests.some(q=>q.path==='music/tracks/2/ticket'));assert.equal(r.nodes.get('audio').paused,false);
});

test('explicit PC sharing updates only the setting without stale playback fields',async()=>{
  const r=runtime();Object.assign(r.music.state,{current:{id:1,title:'Old PC track'},device:'agent:PC',state:'ended',position:90,sessionOwned:true});
  const input=r.nodes.get('xmShareSite');input.checked=true;await input.handlers.change();
  assert.equal(r.music.state.shareSite,true);assert.equal(r.requests.length,1);
  const body=r.requests[0].body;assert.equal(body.share_site,true);assert.equal(body.takeover,false);
  for(const field of ['track_id','device','state','position'])assert(!(field in body),field+' must remain server-owned');
});

test('scrub previews both clocks and the accessible position until release or cancellation',async()=>{
  const r=runtime(), state=r.music.state, bar=r.nodes.get('xmSeek'), audio=r.nodes.get('audio');
  const song={id:1,title:'Example',duration:150};
  Object.assign(state,{tracks:[song],current:song,duration:150,state:'playing',sessionOwned:true});
  const values={};
  bar.setAttribute=(k,v)=>values[k]=v;
  audio.currentTime=20;audio.handlers.timeupdate();
  bar.value='95';bar.handlers.input();
  audio.currentTime=21;audio.handlers.timeupdate();
  assert.equal(state.position,21);
  assert.equal(r.nodes.get('xmPosition').textContent,'1:35');
  assert.equal(r.nodes.get('xmDuration').textContent,'−0:55');
  assert.equal(values['aria-valuetext'],'1:35 из 2:30');
  assert.equal(r.requests.length,0);
  bar.handlers.pointercancel();
  assert.equal(r.nodes.get('xmPosition').textContent,'0:21');
  assert.equal(r.nodes.get('xmDuration').textContent,'−2:09');
  assert.equal(bar.value,21);
  assert.equal(audio.currentTime,21);
  bar.value='99';bar.handlers.input();bar.handlers.change();await tick();
  assert.equal(audio.currentTime,99);
  assert.equal(r.requests[0].body.position,99);
});

test('finishing a queue survives pagehide and seeking into it becomes paused at the requested position',async()=>{
  const r=runtime(), state=r.music.state, audio=r.nodes.get('audio');
  const song={id:1,title:'Example',duration:120};
  Object.assign(state,{tracks:[song],current:song,queue:[1],state:'playing',duration:120,position:120,sessionOwned:true});
  audio.currentTime=120;audio.paused=true;audio.handlers.ended();await tick();
  assert.equal(state.state,'ended');
  r.events.pagehide();await tick();
  assert.equal(state.state,'ended');
  assert.equal(r.requests.at(-1).body.state,'ended');
  await r.music.seek(36);await tick();
  assert.equal(state.state,'paused');assert.equal(state.position,36);
  await r.music.toggle();
  assert.equal(audio.currentTime,36);
  assert.ok(!audio.paused);assert(!r.requests.some(q=>q.path==='music/transfers'));
});

test('a late PC seek cannot replace a different song or override a newer seek',async()=>{
  const send=[];
  const r=runtime((p,o)=>p==='music/control'?
    {status:200,data:{ok:true,command_id:send.length+1}}:p.startsWith('music/control/')?
    new Promise(resolve=>send.push(pos=>resolve({status:200,data:{ok:true,status:'completed',
      result:{ok:true,details:{track_id:1,state:'playing',position_sec:pos,duration_sec:130}}}}))):undefined);
  const a={id:1,title:'First',duration:130},b={id:2,title:'Second',duration:120},s=r.music.state;
  Object.assign(s,{current:a,tracks:[a,b],sessionOwned:true,device:'agent:PC',state:'playing',duration:130});
  const first=r.music.seek(20);await tick();const second=r.music.seek(60);await tick();
  send[1](60);await second;send[0](20);await first;
  assert.equal(s.position,60);
  const late=r.music.seek(90);await tick();
  Object.assign(s,{current:b,position:5,duration:120,state:'paused'});
  send[2](90);await late;
  assert.equal(s.current.id,2);assert.equal(s.position,5);assert.equal(s.state,'paused');
});

test('dragging PC volume previews locally; a polling tick cannot move the thumb or resurrect an old volume',async()=>{
  let resolveVolume;
  const r=runtime(p=>p==='music/control/1'?new Promise(ok=>{resolveVolume=ok;}):p==='music/players'?
    {status:200,data:{ok:true,players:[{source_name:'PC',online:true,available:true,
      music_player:{state:'playing',track_id:4,position_sec:12,duration_sec:130,volume:22}}]}}:undefined);
  const a={id:4,title:'Voice',duration:130},s=r.music.state;
  Object.assign(s,{current:a,tracks:[a],sessionOwned:true,device:'agent:PC',state:'playing',duration:130,volume:40});
  const bar=r.nodes.get('xmVolume');
  bar.value=83;bar.handlers.input();
  await r.intervals[0]();
  assert.equal(bar.value,83); assert.equal(s.volume,22); assert.equal(s.position,12);
  bar.handlers.pointercancel();
  assert.equal(bar.value,22);assert.equal(r.requests.length,1);
  bar.value=70;bar.handlers.input();bar.value=86;bar.handlers.input();bar.handlers.change();await tick();
  const writes=r.requests.filter(q=>q.method==='POST');
  assert.equal(writes.length,1);assert.equal(writes[0].body.volume,86);
  assert.equal(writes[0].body.source_name,'PC');
  await r.intervals[0]();
  assert.equal(bar.value,86);
  assert.equal(r.requests.filter(q=>q.path==='music/players').length,1);
  resolveVolume({status:200,data:{ok:true,status:'completed',result:{ok:true,details:{volume:85}}}});
  await tick();assert.equal(s.volume,85);assert.equal(bar.value,85);
});

test('switching a track mid-drag never dispatches that gesture against the new track',async()=>{
  const r=runtime(), state=r.music.state, seek=r.nodes.get('xmSeek'), volume=r.nodes.get('xmVolume');
  const first={id:1,title:'First',duration:120},second={id:2,title:'Second',duration:200};
  Object.assign(state,{tracks:[first,second],current:first,device:'agent:PC',state:'playing',duration:120,volume:32});
  seek.value=111;seek.handlers.input();volume.value=80;volume.handlers.input();
  Object.assign(state,{current:second,position:10,duration:200,volume:56});
  seek.handlers.change();volume.handlers.change();await tick();
  assert.equal(r.requests.length,0);assert.equal(seek.value,10);assert.equal(volume.value,56);
});

test('read-only media volume has a useful hint, not a fake local slider; PC and native stay adjustable',async()=>{
  for (const locked of [false,true]) {
    const r=runtime(undefined,{locked}),song={id:1,title:'Fixture',duration:70};
    Object.assign(r.music.state,{tracks:[song],current:song,sessionOwned:true,device:'local'});
    const audio=r.nodes.get('audio');
    assert.equal(audio.volume,1,'silent capability probe must restore the level');
    audio.handlers.playing();
    assert.equal(r.nodes.get('xmVolumeControl').hidden,locked);
    assert.equal(r.nodes.get('xmSystemVolume').hidden,!locked);
    const bar=r.nodes.get('xmVolume');bar.value=35;bar.handlers.input();bar.handlers.change();
    assert.equal(audio.volume,locked?1:0.35);
    r.music.state.device='agent:PC';
    await r.intervals[0]();
    assert.equal(r.nodes.get('xmVolumeControl').hidden,false);
    r.music.state.device='local';
    const sent=[];
    r.window.XASS_NATIVE_AUDIO=true;
    r.window.webkit={messageHandlers:{xassAudio:{postMessage:m=>sent.push(m)}}};
    r.events['xass:native-audio']({detail:{trackId:1,position:30,state:'playing'}});
    assert.equal(r.nodes.get('xmVolumeControl').hidden,false);
    bar.value=51;bar.handlers.input();bar.handlers.change();
    assert.equal(sent.at(-1).volume,51);
  }
});

test('music shortcuts must not hijack unrelated pages, text input or focused buttons',()=>{
  const r=runtime(), state=r.music.state;
  const fire=()=>{let taken=false;r.events.keydown({key:'ArrowUp',preventDefault(){taken=true;}});return taken;};
  Object.assign(state,{current:{id:42,title:'Song'},volume:75});
  assert.equal(fire(),false);
  state.playerOpen=true;
  r.document.activeElement={tagName:'INPUT'};
  assert.equal(fire(),false);
  r.document.activeElement={tagName:'BUTTON',closest:()=>true};
  assert.equal(fire(),false);
  assert.equal(state.volume,75);
  r.document.activeElement=null;
  assert.equal(fire(),true);
  assert.equal(state.volume,80);
});
