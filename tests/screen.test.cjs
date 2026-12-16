'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs');
const example='m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=candidate:dummy\r\n';
const turn=()=>new Promise(resolve=>setImmediate(resolve));
const id='A'.repeat(22);
function fixture(){
  const peers=[],messages=[],notes=[],timers=new Map();
  class Peer{
    constructor(options){this.options=options;peers.push(this);this.iceGatheringState='complete';}
    addTransceiver(t,p){this.direction=p.direction;this.track=t}
    async createOffer(){return {sdp:example,type:'offer'}}
    async createAnswer(){return {sdp:example,type:'answer'}}
    async setLocalDescription(d){this.localDescription=d;this.signalingState='have-local-offer'}
    async setRemoteDescription(d){this.remote=d;}
    getTransceivers(){return [this]}
    close(){this.closed=true;}
  }
  const track={readyState:'live',stop(){this.stopped=true}};
  const stream={getVideoTracks:()=>[track],getTracks:()=>[track]};
  let capture;
  const root={
    crypto:require('node:crypto').webcrypto, XAIPS:{encode:()=>id},
    RTCPeerConnection:Peer,document:{hidden:false},navigator:{mediaDevices:{
      getDisplayMedia:async opts=>{capture=opts;return stream;}
    }},
    setTimeout(fn,ms){timers.set(fn,ms);return fn;},clearTimeout(fn){timers.delete(fn);}
  };
  vm.runInNewContext(fs.readFileSync(require.resolve('../assets/miniapp-screen.js'),'utf8'),root);
  const api=new root.XassScreen(async msg=>{messages.push(msg)},()=>{},s=>notes.push(s));
  return {api,root,stream,track,peers,messages,notes,timers,capture:()=>capture};
}
test('no ICE or track before recipient consent; no audio or third-party relay; native stop tears down',async()=>{
  const f=fixture();
  await f.api.present();
  assert.equal(f.capture().audio,false);
  assert.equal(f.messages[0].type,'screen-invite');
  assert.equal(f.peers.length,0);
  f.api.receive({type:'screen-watch',id:'B'.repeat(22)});
  assert.equal(f.peers.length,0);
  f.api.receive({type:'screen-watch',id});
  await turn();
  const pc=f.peers[0];
  assert.equal(pc.options.iceServers.length,0);
  assert.equal(pc.direction,'sendonly');
  assert.equal(f.messages[1].type,'screen-offer');
  f.api.receive({type:'screen-answer',id,sdp:example});
  assert.equal(pc.remote.type,'answer');
  f.track.onended();
  assert.ok(f.track.stopped&&pc.closed);
  assert.equal(f.timers.size,0);
  assert.equal(f.messages.at(-1).type,'screen-end');
});
test('view is receive-only; refuses hidden requests or microphone and data channels',async()=>{
  const f=fixture();
  f.root.document.hidden=true;
  f.api.receive({type:'screen-invite',id});
  assert.equal(f.messages[0].type,'screen-end');
  assert.ok(!f.api.live);
  f.root.document.hidden=false;
  for(const sdp of [example,'m=audio foo',example+'m=application 9']){
    f.api.receive({type:'screen-invite',id});
    if(sdp!==example)f.api.watch();
    f.api.receive({type:'screen-offer',id,sdp});
    assert.equal(f.peers.length,0);
    assert.ok(!f.api.live);
  }
  f.api.receive({type:'screen-invite',id});
  f.api.watch();
  f.api.receive({type:'screen-offer',id,sdp:example});
  await turn();
  assert.equal(f.peers[0].direction,'recvonly');
  assert.equal(f.messages.at(-1).type,'screen-answer');
  assert.equal(f.capture(),undefined);
  f.api.receive({type:'screen-end',id});
  assert.ok(f.peers[0].closed);
});
test('screen chosen after timeout stops immediately and does not send an invitation',async()=>{
  const f=fixture();
  const pending=f.api.present();
  const [expired,ms]=[...f.timers][0];
  assert.equal(ms,45000);
  expired();
  await pending;
  assert.ok(f.track.stopped);
  assert.ok(!f.api.live);
  assert.ok(f.messages.every(m=>m.type==='screen-end'));
});
