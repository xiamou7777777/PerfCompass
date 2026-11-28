// Browser-only persistence. The host supplies an account-scoped opaque key, never a token.
export async function openStore() {
  return new Promise((resolve,reject)=>{
    const req = indexedDB.open('perfdog-univer-v1',1);
    req.onupgradeneeded = () => req.result.createObjectStore('books',{keyPath:'key'});
    req.onsuccess = () => resolve(req.result); req.onerror = () => reject(req.error);
  });
}
export async function readBook(key) {
  const db = await openStore();
  try { return await new Promise((resolve,reject)=>{const r=db.transaction('books').objectStore('books').get(key);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);}); }
  finally { db.close(); }
}
export async function saveBook(key,signature,snapshot) {
  const db = await openStore();
  try { await new Promise((resolve,reject)=>{const tx=db.transaction('books','readwrite');tx.objectStore('books').put({key,signature,snapshot,updated:Date.now()});tx.oncomplete=resolve;tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error);}); }
  finally { db.close(); }
}
