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
 captionPreview:p=>{if(opened==='exchange')capShow({...p,exchange:lastExchange})},
 exchange:showExchange,exchangeDone:()=>{if(opened==='exchange')closeBox();go('queue');note('Перевод подтверждён. Ход сборки появится в очереди.')},
 files:files=>{
   s.files=files
   if(!files.some(f=>f.id===s.current))s.current=files[0]?.id||''
   if(view==='home')render()
 },
 clip:updateClip,tasks:updateJobs,queued:()=>{s.jobFilter='all';go('queue');note('Задание сохранено в очереди.')},
 catalog:p=>{catalog=p;if(view==='home')$('.setup').outerHTML=options();if(view==='models'||view==='voices'&&s.library==='voices')render()},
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
// The audio review uses its own modal, independent of navigation re-renders.
let mixDialog=null,mixState=null,mixRequest=0,mixTicket=null
function mixStop(){
 if(!mixDialog)return
 const audio=$('audio',mixDialog)
 audio.pause();audio.removeAttribute('src');audio.load()
 $('[data-mix="accept"]',mixDialog).disabled=true
 mixTicket=null
}
function mixCommand(action,data={}){
 if(mixState)send('mixReview',{token:mixState.token,action,...data})
}
function mixRender(){
 if(!mixDialog||!mixState)return
 mixStop()
 const get=k=>$('[data-mix="'+k+'"]',mixDialog)
 const duck=get('duck').value
 const choices={keep:get('keep').checked,original:Number(get('original').value),
   voice:Number(get('voice').value),duck:duck==='auto'?null:duck==='on'}
 $('[data-mix="status"]',mixDialog).textContent='Подготовка аудио…'
 mixCommand('render',{requestId:++mixRequest,mode:get('mode').value,choices})
}
function mixOpen(p){
 if(mixState?.token===p.token&&p.requestId<mixRequest)return
 if(mixState?.token!==p.token){
   if(mixDialog){mixStop();mixDialog.close();mixDialog.remove()}
   closeBox(false)
   mixDialog=document.createElement('dialog')
   mixDialog.setAttribute('aria-label','Предпрослушивание аудиомикса')
   mixDialog.innerHTML='<header class="dt"><h2>Предпрослушивание аудиомикса</h2></header>'+
   '<div class="dc stack"><label class="checkrow"><input type="checkbox" data-mix="keep"> Сохранить оригинал</label>'+
   '<label>Оригинал: <output data-mix="originalValue"></output>%<input type="range" min="0" max="100" step="1" data-mix="original" aria-label="Громкость оригинала"></label>'+
   '<label>Перевод: <output data-mix="voiceValue"></output>%<input type="range" min="50" max="150" step="1" data-mix="voice" aria-label="Громкость перевода"></label>'+
   '<label>Приглушение фона <select data-mix="duck"><option value="auto">Авто (прежний режим)</option><option value="on">Включено</option><option value="off">Выключено</option></select></label>'+
   '<label>Прослушать <select data-mix="mode"><option value="mix">Совместный микс</option><option value="original">Оригинал</option><option value="voice">Перевод</option></select></label>'+
   '<audio controls preload="metadata" style="width:100%" aria-label="Аудиоплеер микса"></audio>'+
   '<p data-mix="clock" class="muted small" aria-live="off"></p><p data-mix="status" role="status">Подготовка аудио…</p></div>'+
   '<div class="db"><button type="button" class="btn" data-mix="cancel">Отмена</button><button type="button" class="btn" data-mix="retry">Обновить</button><button type="button" class="btn primary" data-mix="accept" disabled>Собрать видео</button></div>'
   document.body.append(mixDialog)
   const dialog=mixDialog,get=k=>$('[data-mix="'+k+'"]',dialog),audio=$('audio',dialog)
   dialog.addEventListener('cancel',e=>{e.preventDefault();mixStop();mixCommand('cancel')})
   get('cancel').onclick=()=>{mixStop();mixCommand('cancel')}
   get('retry').onclick=mixRender
   get('accept').onclick=()=>{
      if(mixTicket===null||get('accept').disabled)return
      const ticket=mixTicket
      mixStop();mixCommand('accept',{requestId:mixRequest,ticket})
   }
   for(const name of ['keep','original','voice','duck','mode'])get(name).onchange=mixRender
   for(const name of ['original','voice'])get(name).oninput=()=>{get(name+'Value').textContent=get(name).value}
   audio.addEventListener('timeupdate',()=>{if(Number.isFinite(audio.duration))get('clock').textContent=tm(audio.currentTime)+' / '+tm(audio.duration)})
   audio.addEventListener('error',()=>{
     if(audio.hasAttribute('src')){
       get('accept').disabled=true;get('status').textContent='Не удалось воспроизвести аудио. Обновите предпрослушивание.'
     }
   })
   dialog.showModal()
   mixRequest=0
 }
 mixState=p;mixRequest=p.requestId
 mixStop()
 const get=k=>$('[data-mix="'+k+'"]',mixDialog)
 get('keep').checked=p.keep;get('keep').disabled=!p.hasOriginal
 get('original').value=p.original;get('originalValue').textContent=p.original
 get('original').disabled=!p.hasOriginal||!p.keep
 get('voice').value=p.voice;get('voiceValue').textContent=p.voice
 get('duck').value=p.duck===null?'auto':p.duck?'on':'off';get('duck').disabled=!p.hasOriginal||!p.keep
 get('mode').value=p.mode;get('mode').querySelector('[value="original"]').disabled=!p.hasOriginal
 get('clock').textContent='00:00 / '+tm(p.duration)
 get('status').textContent='Подготовка аудио…'
}
updates.mixState=mixOpen
updates.mixReady=p=>{
 if(!mixDialog||mixState?.token!==p.token||p.requestId!==mixRequest||p.ticket!==mixState.ticket||!/^[a-f0-9]{32}$/.test(p.id))return
 const audio=$('audio',mixDialog),accept=$('[data-mix="accept"]',mixDialog),status=$('[data-mix="status"]',mixDialog)
 const ticket=p.ticket,request=p.requestId
 mixTicket=ticket;accept.disabled=true
 audio.onloadedmetadata=()=>{
   if(mixTicket!==ticket||mixRequest!==request)return
   status.textContent='Готово. '+(mixState.keep&&mixState.duck===true&&!mixState.effective?'Приглушение недоступно — используется фиксированный микс.':'')
   accept.disabled=p.mode!=='mix'
 }
 audio.src='https://preview.zeter.invalid/'+p.id
}
updates.mixError=p=>{
 if(mixDialog&&mixState?.token===p.token&&p.requestId===mixRequest){
   mixStop();$('[data-mix="status"]',mixDialog).textContent=p.message
 }
}
updates.mixDone=token=>{
 if(mixDialog&&mixState?.token===token){
   mixStop();mixDialog.close();mixDialog.remove();mixDialog=null;mixState=null
 }
}
send('ready')
