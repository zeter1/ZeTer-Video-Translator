let modelTab='all',dictionary=null,pronTimer,pronError=''
const component=k=>catalog.items.find(m=>m.id===k)
function voices(){
 const offline=catalog.items.filter(m=>m.kind==='voice').flatMap(m=>{
   const piper=m.engine==='piper',ready=!piper||component('piper-engine')?.available
   return Object.entries(m.choices).map(([id,name])=>({
     id,key:id,engine:'piper',name,brand:piper?'Piper':'Silero',
     ok:m.available&&ready,needed:m.available&&!ready?'piper-engine':m.id
   }))
 })
 const edge=s.voices['Русский'].map((name,i)=>({name,key:name,id:'edge'+i,engine:'edge',ok:true}))
 return [...offline,...edge]
}
function preferred(){
 const list=voices(),local=list.find(v=>v.id===s.local),edge=list.find(v=>v.key===s.edge)||list.find(v=>v.engine==='edge')
 return target()==='Русский'&&(s.policy!=='edge')?local||edge:edge
}
function voiceRows(all=false){
 return voices().filter(v=>all||s.voiceTab==='all'||s.voiceTab===v.engine).map(v=>{
   const sel=v.id===preferred().id&&target()==='Русский',playing=voicePlaying===v.id
   const pending=state.planned.includes(v.needed)
   return `<article class="vline ${sel?'chosen':''} ${playing?'speaking':''}">
   ${ib('sample',playing?'Остановить образец':'Пример голоса '+v.name,playing?'Pause':'Play',v.id,'listen',15,!v.ok)}
   <div class="stretch"><strong>${esc(v.name)}</strong><p class="dim small">${v.engine==='piper'?'На компьютере':'Edge · Онлайн'}</p></div>
   ${sel&&s.policy!=='auto'&&v.ok?tag('Выбран','violet','Check'):v.ok?btn('useVoice','Выбрать','',v.id,'smallbtn flat'):btn('modelInfo',pending?'Отложено':'Установить',pending?'Clock3':'Download',v.needed,'smallbtn',pending)}</article>`
 }).join('')
}
function voicePage(){
 const isDict=s.library==='dict',v=preferred(),local=v.engine==='piper'
 return `<div class="stack-lg"><div class="toolbar">${seg('library',[['voices','Голоса','Mic'],['dict','Произношение','BookOpen']],s.library,'Раздел речи')}${!isDict?chips('voiceTab',[['all','Все'],['piper','На компьютере'],['edge','Онлайн']],s.voiceTab):''}</div>
 ${target()!=='Русский'?hint('Languages','Здесь представлены русские голоса. Для выбора голоса на другом языке откройте параметры перевода.') :''}
 <div class="voicegrid"><div class="stack-sm">${isDict?`<section class="panel pad stack"><h2>Словарь произношения</h2><p class="muted">Укажите написание и произношение через знак равенства, по одной паре в строке.</p><textarea id="words" data-k="pron" rows="8" maxlength="4000" aria-label="Словарь произношения" placeholder="Например, CRM = си ар эм">${esc(dictionary??s.pron)}</textarea><span class="bad small" id="wordError" role="alert">${esc(pronError)}</span>${hint('Captions','Замены касаются только озвучки. Исходный текст и субтитры не меняются.')}</section>`:voiceRows()}</div>
 <div class="stack"><section class="panel pad stack"><div class="subhead"><h2>Образец голоса</h2>${tag(local?v.brand:'Edge',local?'good':'blue',local?'Laptop':'Cloud')}</div>
 ${field('Текст для примера',`<textarea rows="4" data-k="sample" maxlength="400" aria-label="Текст для примера">${esc(s.sample)}</textarea>`)}
 ${isDict?`<div class="inset small stack-sm"><span class="dim">Что произнесёт диктор</span><p id="heard"></p></div>`:''}
 <div class="between"><span class="muted">Темп образца</span>${pick('sampleSpeed',['1.00',...s.speeds].map(v=>[v,v.replace('.',',')+'×']),s.sampleSpeed,'Темп образца')}</div>
 ${btn('sample','Образец · '+esc(v.name),'Play',v.id,'primary full',!v.ok)}
 <div class="small dim" data-sound>${local?'Текст озвучивается на компьютере.':'Перед отправкой текста в Edge программа спросит разрешение.'}</div></section>
 <section class="panel pad stack"><h3>Для новых переводов</h3>${target()!=='Русский'?'<p class="small muted">Для других языков замена голосов автоматическая. Онлайн и локальный режимы настраиваются для русского языка.</p>':`${pick('policy',[['auto','Локальный голос по умолчанию'],['edge','Только выбранный Edge'],...(target()==='Русский'?[['piper','Только выбранный локальный голос']]:[])],s.policy,'Если голос недоступен')}
 <p class="small muted">${s.policy!=='auto'?'Если диктор недоступен, задача остановится. Готовые реплики сохранятся.':'Если основной голос недоступен, выберите другой в списке.'} Задания в очереди сохраняют свой голос.</p>`}
 ${field('Локальный голос',pick('local',[['','Выберите голос'],...voices().filter(v=>v.engine==='piper'&&v.ok).map(v=>[v.id,v.name])],s.local,'Локальный голос'))}</section></div></div></div>`
}
function selectVoice(){
 if(target()!=='Русский')return box('selectVoice','Голос озвучки',field(esc(target()),pick('edge',s.voices[target()],s.edge,'Голос')),finishBox())
 box('selectVoice','Голос озвучки',`<div class="stack-sm">${btn('autoVoice','Локальный голос по умолчанию','Sparkles','','flat')}${voiceRows(true)}<small data-sound class="muted"></small></div>`,link('go','Голоса и произношение','AudioLines','voices')+finishBox(),'wide')
}
function playSample(engine,key,text,speed,token=''){
 if(voicePlaying){send('stop');return}
 if(!text.trim()||text.length>400)return note('Для образца нужно от 1 до 400 знаков.')
 if(view==='voices'&&s.library==='dict'&&(pronError||dictionary!==null&&dictionary!==s.pron))return note('Исправьте словарь произношения.')
 $('video')?.pause()
 voicePlaying=voices().find(v=>v.key===key)?.id||engine
 send('sample',{engine,key,text,speed,review:token})
}
function audio([playing,msg]){
 if(!playing)voicePlaying=''
 $$('[data-sound]').forEach(x=>x.textContent=msg)
 $$('[data-a="sample"],[data-a="sampleLine"]').forEach(b=>{
   const on=playing&&b.dataset.v===voicePlaying
   b.closest('.vline')?.classList.toggle('speaking',on)
   if($('svg',b))$('svg',b).outerHTML=ic(on?'Pause':'Play',16,'fill')
   b.title=on?'Остановить образец':'Прослушать образец'
   b.setAttribute('aria-label',b.title)
 })
 if(msg&&!opened)note(msg)
}
inps.pron=el=>{dictionary=el.value;clearTimeout(pronTimer);pronTimer=setTimeout(()=>opt('pron',dictionary),220)}
changes.pron=el=>{clearTimeout(pronTimer);opt('pron',el.value)}
inps.sample=el=>{s.sample=el.value;if($('#heard'))send('say',s.sample)}
changes.sampleSpeed=el=>s.sampleSpeed=el.value
changes.local=el=>{
 const v=voices().find(x=>x.id===el.value&&x.ok)
 if(v)opt(v.engine==='edge'?'ruEdge':'piper',v.key)
 else el.value=view==='home'&&s.policy==='edge'?(voices().find(x=>x.key===s.edge)?.id||''):s.local
}
Object.assign(actions,{
 library:k=>{s.library=k;render()},voiceTab:k=>{s.voiceTab=k;render()},selectVoice,
 autoVoice:()=>{closeBox();opt('policy','auto')},
 useVoice:id=>{
   if(target()!=='Русский')return confirmBox('Перевод на русский','Изменить язык новых переводов на русский и выбрать этот голос?','applyVoice',id,'Выбрать')
   actions.applyVoice(id)
 },
 applyVoice:id=>{
   const v=voices().find(x=>x.id===id);closeBox();opt(v.engine==='piper'?'piper':'ruEdge',v.key)
 },
 sample:id=>{
   const v=voices().find(x=>x.id===id)
   if(v&&!v.ok)return actions.modelInfo(v.needed)
   if(v)playSample(v.engine,v.key,s.sample,s.sampleSpeed)
 }
})
