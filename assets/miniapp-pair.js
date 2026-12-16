/* Non-extractable, account-scoped HMAC. No plain keys in URLs or localStorage. */
(() => {
  'use strict';
  function operate(subject, mode, key){
    if (!subject || !Number.isSafeInteger(subject)) return Promise.reject(Error('Войдите в XASS заново'));
    return new Promise((resolve,reject)=>{
      const req=indexedDB.open('xass-personal-pair-v1',1);
      const fail=()=>reject(Error('Хранилище браузера недоступно. Воспользуйтесь кодом.'));
      req.onupgradeneeded=()=>req.result.createObjectStore('pairs');
      req.onerror=fail;
      req.onblocked=fail;
      req.onsuccess=()=>{
        const db=req.result;
        try{
          const tx=db.transaction('pairs',mode==='read'?'readonly':'readwrite');
          const store=tx.objectStore('pairs');
          const op=mode==='remove'?store.delete(subject):mode==='write'?store.put(key,subject):store.get(subject);
          tx.oncomplete=()=>{db.close();resolve(op.result);};
          tx.onerror=tx.onabort=()=>{db.close();fail();};
        }catch(e){db.close();fail();}
      };
    });
  }
  const owner=()=>window.XASS.state.owner?window.XASS.state.boot?.user?.id:null;
  const usable=key=>key?.type==='secret' && key.extractable===false && key.algorithm?.name==='HMAC'
    && key.algorithm.length===256 && key.usages.includes('sign') && key.usages.includes('verify');
  window.XassPair=Object.freeze({
    async read(){
      const id=owner();
      const key=await operate(id,'read');
      return id===owner() && usable(key)?key:null;
    },
    async save(ch){
      const id=owner();
      if (!ch?.ready||ch.remembered||!id)throw Error('Сначала подтвердите код на обоих устройствах.');
      const key=await ch.session.localPair();
      if (!ch.ready || id!==owner() || !usable(key))throw Error('Сеанс уже завершён');
      await operate(id,'write',key);
    },
    forget(){return operate(owner(),'remove');}
  });
})();
