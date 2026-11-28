// Column movement is a layout operation, not permission to edit source values.
import {IPermissionService} from '@univerjs/core';
import {WorksheetSetCellValuePermission} from '@univerjs/sheets';
import {SOURCE_ID} from './model.mjs';
const ADD='sheet.mutation.add-worksheet-merge', REMOVE='sheet.mutation.remove-worksheet-merge';
export function isSourceColumnMove(params,count,rowCount) {
  const from=params.range || params.fromRange || params.sourceRange;
  const to=params.toRange || params.targetRange;
  return !!from && !!to && [from.startColumn,from.endColumn,to.startColumn,from.startRow,from.endRow].every(Number.isInteger) &&
    from.startRow===0 && from.endRow===rowCount-1 && from.startColumn>=0 && from.endColumn>=from.startColumn &&
    from.endColumn<count && to.startColumn>=0 && to.startColumn<=count;
}
export function installColumnReorder({instance,api,book,count,groups,onError}) {
  let disposed=false, internal=0, operations=0, leased=false, releaseTimer;
  const permissions=instance.__getInjector().get(IPermissionService);
  const valuePoint=new WorksheetSetCellValuePermission(book.getId(),SOURCE_ID);
  // The native MoveCols command requires SetCellValue even though it only reorders
  // cells. Lease that point during the gesture/undo transaction; the command guard
  // ALWAYS rejects source value/formula/paste writes, including during this lease.
  // Insert/Delete permissions are never changed. At rest the SDK point is false.
  function lease() {
    clearTimeout(releaseTimer);
    if(!leased){permissions.updatePermissionPoint(valuePoint.id,true);leased=true;}
    releaseTimer=setTimeout(finish,60000); // interrupted gestures must never leave a lease behind
  }
  function release() {
    clearTimeout(releaseTimer);operations=0;
    if(leased){permissions.updatePermissionPoint(valuePoint.id,false);leased=false;}
  }
  const pending=new Set(), knownGroups=new Set(groups.filter(Boolean));
  const sheetFor=params=>book.getSheetBySheetId(params?.subUnitId || params?.sheetId || book.getActiveSheet()?.getSheetId());
  const title=(sheet,c)=>sheet.getSheet().getCellRaw(0,c)?.v;
  function mutate(sheet,id,ranges) {
    if(!ranges.length)return;
    internal++;
    try {api.syncExecuteCommand(id,{unitId:book.getId(),subUnitId:sheet.getSheetId(),ranges});}
    finally {internal--;}
  }
  function groupMerges(sheet) {
    return sheet.getSheet().getMergeData().filter(m=>m.startRow===0 && m.endRow===0 && knownGroups.has(title(sheet,m.startColumn)) &&
      (sheet.getSheetId()===SOURCE_ID || Array.from({length:m.endColumn-m.startColumn+1},(_,i)=>title(sheet,m.startColumn+i)).every(v=>v===title(sheet,m.startColumn))));
  }
  function prepare(sheet) {
    if(!sheet)return;
    const merges=groupMerges(sheet);
    if(merges.length){mutate(sheet,REMOVE,merges);pending.add(sheet.getSheetId());}
  }
  function repair() {
    if(disposed)return;
    for(const id of pending) {
      const sheet=book.getSheetBySheetId(id);if(!sheet)continue;
      // Native movement updates values, widths, formulas and plugin references. Only
      // generated group headers are recomputed; user-created merges remain untouched.
      mutate(sheet,REMOVE,groupMerges(sheet));
      const ranges=[];let start=0, previous;
      const width=sheet.getSheet().getColumnCount();
      for(let c=0;c<=width;c++) {
        const value=c<width ? title(sheet,c) : undefined;
        if(c && value!==previous){if(c-start>1 && knownGroups.has(previous))ranges.push({startRow:0,endRow:0,startColumn:start,endColumn:c-1});start=c;}
        previous=value;
      }
      mutate(sheet,ADD,ranges);
    }
    pending.clear();
  }
  const root=document.getElementById('app');
  const down=e=>{
    if(e.button!==0 || e.target.tagName!=='CANVAS')return;
    const rect=e.target.getBoundingClientRect();
    if(rect.height<200)return;
    try {
      const sheet=book.getActiveSheet();if(!sheet)return;
      const header=sheet.getRange(0,0).getCellRect(), zoom=sheet.getZoom();
      const y=e.clientY-rect.top;
      if(y<0 || y>=header.top*zoom || e.clientX-rect.left<header.left*zoom)return;
      if(sheet.getSheetId()===SOURCE_ID)lease();prepare(sheet);
    }catch(error){release();onError(error);}
  };
  const finish=()=>{try{repair();}catch(error){onError(error);}finally{release();}};
  const up=()=>{
    // Native pointer-up starts an async command pipeline. A microtask would revoke
    // the lease before its permission listener runs; wait for the next task instead.
    clearTimeout(releaseTimer);
    releaseTimer=setTimeout(()=>{
      if(!operations)finish();
      else releaseTimer=setTimeout(finish,5000); // canceled/failed command fallback
    },0);
  };
  root.addEventListener('pointerdown',down,true);
  window.addEventListener('pointerup',up,true);
  window.addEventListener('pointercancel',up,true);
  window.addEventListener('blur',up);
  return {
    get internalHeaderChange(){return internal>0;},
    get status(){return {leased,operations,valuePermission:permissions.getPermissionPoint(valuePoint.id)?.value};},
    allowed(params){const s=sheetFor(params);return s && isSourceColumnMove(params,count,s.getSheet().getRowCount());},
    before(event){
      if(['sheet.command.move-cols','sheet.mutation.move-cols','univer.command.undo','univer.command.redo'].includes(event.id)){
        const sheet=sheetFor(event.params), undoRedo=event.id.startsWith('univer.command.');
        if(undoRedo || sheet?.getSheetId()===SOURCE_ID)lease();
        operations++;
        if(undoRedo)prepare(book.getSheetBySheetId(SOURCE_ID));
        prepare(sheet);
      }
    },
    after(event){
      if(['sheet.command.move-cols','sheet.mutation.move-cols','univer.command.undo','univer.command.redo'].includes(event.id)){
        operations=Math.max(0,operations-1);if(!operations)finish();
      }
    },
    dispose(){release();disposed=true;root.removeEventListener('pointerdown',down,true);window.removeEventListener('pointerup',up,true);window.removeEventListener('pointercancel',up,true);window.removeEventListener('blur',up);}
  };
}
