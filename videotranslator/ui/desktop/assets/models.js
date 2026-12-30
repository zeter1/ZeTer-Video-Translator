function modelRow(m){
 const i=m.id,pending=state.planned.includes(i)
 return `<div class="modelitem"><div class="boxicon">${ic(m.kind==='translation'?'Languages':m.kind==='voice_engine'?'Cpu':'AudioLines',21)}</div>
 <div class="stretch stack-sm gap4"><strong>${esc(m.name)}</strong><span class="dim small">${esc(m.quality)} · ${esc(m.size)}</span></div>
 ${m.update?tag('Есть обновление','warn','RefreshCw'):pending?tag('В очереди','warn','Clock3'):m.available?tag('Установлено','good','Check'):tag(esc(m.status),m.status.startsWith('Проблема')?'warn':'muted')}
 <div class="actions">${m.update?btn('updateModel','Обновить','RefreshCw',i,'smallbtn primary',state.busy||state.running):pending?btn('unplan','Отменить','X',i,'smallbtn flat'):m.available?btn('verifyModel','Проверить','ShieldCheck',i,'smallbtn',state.busy||state.running):btn('modelInfo','Установить','Download',i,'smallbtn',state.busy)}
 ${m.removable?ib('removeModel','Удалить '+m.name,'Trash2',i,'',18,state.busy||state.running):''}
 ${ib('modelInfo','Параметры '+m.name,'Ellipsis',i)}</div></div>`
}
function modelPage(){
 const ms=catalog.items.filter(m=>modelTab==='all'||modelTab==='ready'&&m.available||modelTab==='trans'&&m.kind==='translation'||modelTab==='sound'&&m.kind!=='translation')
 return `<div class="stack-lg"><div class="toolbar">${chips('modelTab',[['all','Все'],['ready','Установлены'],['sound','Озвучка']],modelTab)}<div class="flex wrap gap8">${ib('refresh','Обновить список','RotateCcw','','',17,state.busy)}${btn('scan','Проверить обновления','RefreshCw','','smallbtn flat',state.busy||state.running)}</div></div>
 <section class="panel pad stack"><h2>Распознавание речи</h2><p class="small muted">Для начала достаточно одной модели. В режиме «Авто» программа выберет из установленных.</p>${(catalog.speech||[]).filter(m=>modelTab!=='sound'&&(modelTab!=='ready'||m.available)).map(m=>`<div class="modelitem"><div class="boxicon">${ic(m.id==='node'?'Cpu':'Captions',21)}</div><div class="stretch stack-sm gap4"><strong>${esc(m.name)} · ${esc(m.size)}</strong><span class="small muted">${esc(m.description)}</span><span class="small ${m.update?'warn':'dim'}">${m.id==='node'?esc(m.status)+(m.update?' → '+esc(m.target)+' · доступно обновление':''):m.update?'Доступно обновление':esc(m.status)}</span></div><span title="${esc(m.id==='node'?(m.available&&!m.update?'Проверить подпись найденного Node.js.':'Скачать Node.js только для TinyASR. Настройки Windows не изменятся.'):m.blocked?'Установить Node.js вместе с TinyASR.':m.description)}">${btn('speechModels',m.update?'Обновить':m.available&&!m.blocked?'Проверить':'Установить',m.update?'RefreshCw':m.available&&!m.blocked?'ShieldCheck':'Download',m.id,m.update?'smallbtn primary':'smallbtn',state.running||state.busy)}</span>${m.removable?ib('removeSpeech','Удалить '+m.name,'Trash2',m.id,'',18,state.running||state.busy):''}</div>`).join('')}</section>
 <div class="panel pad">${[[false,'Движок и голоса']].map(([k,name])=>{const items=ms.filter(m=>(m.kind==='translation')===k);return items.length?`<section class="modGroup"><h2>${name}</h2><div class="smsp">${items.map(modelRow).join('')}</div></section>`:''}).join('')||empty('Boxes','Список пуст','Здесь появятся установленные модели.')}</div>
 ${hint('Info',esc(state.model))}
 <div class="small dim">${esc(catalog.path)}</div>
 <div class="subhead">${link('go','Посмотреть голоса','AudioLines','voices')}${link('go','Автоматические проверки','Settings','settings')}</div></div>`
}
function modelInfo(k){
 const m=component(k),blocked=state.busy||state.running
 box('model',esc(m.name),`<div class="stack">${hint('Boxes',esc(m.status))}<p>${esc(m.quality)}</p>
 <dl class="infoGrid"><dt>Загрузка</dt><dd>${esc(m.size)}</dd><dt>На диске</dt><dd>${esc(m.disk)} МБ</dd><dt>Лицензия</dt><dd>${esc(m.license)}</dd></dl>
 ${m.engine==='piper'&&m.kind==='voice'&&!component('piper-engine')?.available?hint('Info','Для работы этого голоса также установите движок Piper TTS.'):''}
 ${state.running?'<p class="dim small">Установку можно запланировать после текущего перевода.</p>':''}</div>`,
 (m.removable?btn('removeModel','Удалить','Trash2',k,'flat',blocked):'')+btn('verifyModel','Проверить','ShieldCheck',k,'',blocked)+
 (m.available?btn('updateModel','Обновить','RefreshCw',k,'primary',blocked):btn('install',state.running?'Запланировать':'Установить','Download',k,'primary',state.busy||state.planned.includes(k))))
}
Object.assign(actions,{modelInfo,removeSpeech:k=>send('removeSpeech',k),modelTab:k=>{modelTab=k;render()},scan:()=>send('scan'),refresh:()=>send('refresh')})
for(const [a,op] of Object.entries({verifyModel:'verify',updateModel:'update',removeModel:'remove',install:'install',unplan:'unplan'})){
 actions[a]=k=>{closeBox();send('model',[op,k])}
}
