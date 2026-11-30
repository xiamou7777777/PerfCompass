// 只管理草稿持久化与离开的先后次序；不接触凭据、DOM 或具体的工作簿引擎。
export function createDraftGuard({write,commitEditor,onSaved,onSaveError,onBlocked,onCancelled,onActionError}) {
  let revision=0, savedRevision=0, writing=null, worker=null, pending=null, blocked=null, lastError=null, sequence=0;
  const dirty=()=>revision!==savedRevision;

  function flush(force=false) {
    if(writing)return writing;
    if(!force&&!dirty())return Promise.resolve(true);
    writing=Promise.resolve().then(async()=>{
      do {
        const version=revision;
        await write(); // 写事务完成才承认这个版本；期间新产生的编辑要再写一次。
        savedRevision=version;
      } while(dirty());
      lastError=null;onSaved();return true;
    }).catch(error=>{lastError=error;onSaveError(error);return false;}).finally(()=>{writing=null;});
    return writing;
  }
  function block(error) {
    if(!pending)return;
    blocked=error||Error('无法保存草稿');onBlocked(pending.action,blocked);
  }
  function drain() {
    if(worker)return worker;
    worker=Promise.resolve().then(async()=>{
      while(pending&&!blocked){
        const target=pending;
        if(target.discardRevision!==revision){
          try{await commitEditor();} catch(error){block(error);break;}
          if(pending!==target)continue;
          if(dirty()||writing){
            if(!await flush()){block(lastError);break;}
            // 等事务时用户仍可输入；即使版本尚未改变，也要再确认一次编辑框。
            continue;
          }
        }
        pending=null;
        try {await target.action.run(()=>target.id===sequence);}
        catch(error){onActionError(target.action,error);}
      }
    }).finally(()=>{
      worker=null;
      // 前一动作的完成回调里，也可能刚刚排入一个新请求。
      if(pending&&!blocked)return drain();
    });
    return worker;
  }
  return {
    get dirty(){return dirty();},get blocked(){return !!blocked;},get pendingAction(){return pending?.action;},
    edit(){revision++;},reset(){savedRevision=revision;},flush,
    request(action){
      if(pending)onCancelled(pending.action,'superseded');
      pending={action,id:++sequence};
      if(blocked){onBlocked(action,blocked);return Promise.resolve();}
      return drain();
    },
    retry(){blocked=null;return pending?drain().then(()=>!blocked):flush(true);},
    discard(){
      if(!pending||!blocked)return;
      // 「放弃」只授权当前目标、当前编辑版本；绝不能把没有落盘的数据标为已保存。
      pending.discardRevision=revision;blocked=null;return drain();
    },
    stay(){
      if(!pending||!blocked)return;
      const {action}=pending;pending=null;blocked=null;++sequence;onCancelled(action,'stay');
    },
  };
}
