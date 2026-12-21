document.addEventListener('click',e=>{
 const b=e.target.closest('button[data-a]')
 if(!b||b.disabled)return
 const fn=actions[b.dataset.a]
 if(typeof fn==='function')fn(b.dataset.v,b)
})
document.addEventListener('input',e=>inps[e.target.dataset.k]?.(e.target))
document.addEventListener('change',e=>changes[e.target.dataset.k]?.(e.target))
document.addEventListener('keydown',e=>{
 if(e.altKey||e.ctrlKey||e.metaKey||e.isComposing||e.defaultPrevented)return
 if($dlg.open||e.target.matches('input,textarea,select,button,summary'))return
 if(e.key===' '&&$('video')){e.preventDefault();$('[data-a="play"]').click()}
 if(view==='editor'&&review&&['ArrowUp','ArrowDown'].includes(e.key)){
   e.preventDefault();setPhrase(s.phrase+(e.key==='ArrowDown'?1:-1))
 }
})
$dlg.addEventListener('cancel',e=>{e.preventDefault();closeBox()})
const updates={
 state:showState,form:settingsChanged,status:refreshStatus,
 files:files=>{
   s.files=files
   if(!files.some(f=>f.id===s.current))s.current=files[0]?.id||''
   if(view==='home')render()
 },
 clip:updateClip,tasks:updateJobs,queued:()=>{s.jobFilter='all';go('queue');note('Задание сохранено в очереди.')},
 catalog:p=>{catalog=p;if(view==='models'||view==='voices'&&s.library==='voices')render()},
 logs:events=>{
   const had=s.events.length
   s.events=s.events.concat(events).slice(-2000)
   if(view==='logs'){
     if(!had||events.some(e=>e[3]&&!Array.from($('[data-k="logTask"]').options).some(o=>o.value===e[3])))render()
     else $('#logRows').innerHTML=logRows()
   }
 },
 cleared:()=>{s.events=[];actions.allLogs()},
 review:startReview,invalid:([idx,msg])=>{if(review){if(view!=='editor')go('editor');setPhrase(idx,msg)}},
 bulk,reviewDone:token=>{
   if(review?.token!==token)return
   review=null;s.jobs=s.jobs.map(makeJob)
   if(view==='editor')go('queue')
   else updateNav()
 },
 audio,say:p=>{if($('#heard'))$('#heard').textContent=p},
 pronError:msg=>{pronError=msg;if($('#wordError'))$('#wordError').textContent=msg;else note(msg)},
 notices:items=>{notices=items;unread=!!items.length;updateNav();if(opened==='bell')bell()},
 note,error:msg=>{voicePlaying='';note(msg)}
}
window.chrome.webview.addEventListener('message',e=>{
 const [kind,p]=e.data
 updates[kind]?.(p)
})
send('ready')
