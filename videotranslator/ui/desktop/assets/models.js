function modelRow(m){
 const i=m.id,pending=state.planned.includes(i)
 if(m.readOnly)return `<div class="modelitem"><div class="boxicon">${ic('Cpu',21)}</div>
 <div class="stretch stack-sm gap4"><strong>${esc(m.name)}</strong><span class="dim small">${esc(m.quality)} · ${esc(m.size)}</span></div>
 ${tag(esc(m.status),'muted')}<div class="actions">${m.engine==='qwen_base'&&state.qwenBaseActive?btn('rightsModel','Остановить и отозвать','ShieldCheck',i,'smallbtn',state.busy):''}${ib('modelInfo','Параметры '+m.name,'Ellipsis',i)}</div></div>`
 return `<div class="modelitem"><div class="boxicon">${ic(m.kind==='translation'?'Languages':m.kind==='voice_engine'?'Cpu':'AudioLines',21)}</div>
 <div class="stretch stack-sm gap4"><strong>${esc(m.name)}</strong><span class="dim small">${esc(m.quality)} · ${esc(m.size)}</span></div>
 ${pending?tag('В очереди','warn','Clock3'):m.available?tag('Установлено','good','Check'):tag(esc(m.status),m.status.startsWith('Проблема')?'warn':'muted')}
 <div class="actions">${pending?btn('unplan','Отменить','X',i,'smallbtn flat'):m.available?btn('verifyModel','Проверить','ShieldCheck',i,'smallbtn',state.busy||state.running):btn('modelInfo','Установить','Download',i,'smallbtn',state.busy)}
 ${ib('modelInfo','Параметры '+m.name,'Ellipsis',i)}</div></div>`
}
function modelPage(){
 const ms=catalog.items.filter(m=>modelTab==='all'||modelTab==='ready'&&m.available||modelTab==='trans'&&m.kind==='translation'||modelTab==='sound'&&m.kind!=='translation')
 return `<div class="stack-lg"><div class="toolbar">${chips('modelTab',[['all','Все'],['ready','Установлены'],['trans','Переводчики'],['sound','Озвучка']],modelTab)}<div class="flex wrap gap8">${ib('refresh','Обновить список','RotateCcw','','',17,state.busy)}${btn('scan','Проверить обновления','RefreshCw','','smallbtn flat',state.busy||state.running)}</div></div>
 <div class="panel pad">${[[true,'Перевод на компьютере'],[false,'Движок и голоса']].map(([k,name])=>{const items=ms.filter(m=>(m.kind==='translation')===k);return items.length?`<section class="modGroup"><h2>${name}</h2><div class="smsp">${items.map(modelRow).join('')}</div></section>`:''}).join('')||empty('Boxes','Список пуст','Здесь появятся установленные модели.')}</div>
 ${hint('Info',esc(state.model))}${state.qwenPrivateBusy?btn('cancelQwen','Отменить Qwen','X',state.qwenPrivateBusy,'flat'):''}
 <div class="small dim">${esc(catalog.path)}</div>
 <div class="subhead">${link('go','Посмотреть голоса','AudioLines','voices')}${link('go','Автоматические проверки','Settings','settings')}</div></div>`
}
function modelInfo(k){
 const m=component(k),blocked=state.busy||state.running
 if(m.readOnly){box('model',esc(m.name),`<div class="stack">${hint('Info',esc(m.status))}
 <dl class="infoGrid"><dt>Загрузка</dt><dd>${esc(m.size)}</dd><dt>На диске</dt><dd>${esc(m.diskNote)}</dd><dt>Лицензия</dt><dd>${esc(m.license)}</dd></dl>
 ${m.licenseTerms.map(([name,url])=>`<p class="dim small">${esc(name)}: ${esc(url)}</p>`).join('')}
 <p class="dim small">${m.privateQwen?'Приватная проверка: установка из закреплённых локальных пакетов. Публичный выпуск закрыт.':'Установка и выбор голоса пока недоступны.'}</p></div>`,
 ['qwen_custom','qwen_base'].includes(m.engine)?(m.privateQwen?btn('install','Установить','Download',k,'primary',blocked)+btn('updateModel','Восстановить модель','RefreshCw',k,'',blocked)+btn('selectQwen','Выбрать голос','AudioLines',k,'',blocked)+(m.privateSelected?btn('previewQwen','Прослушать','Play',k,'',blocked)+btn('clearQwen','Снять выбор','X',k,'flat',blocked):''):'')+btn('verifyModel','Проверить','ShieldCheck',k,'',blocked)+btn('removeModel','Удалить','Trash2',k,'flat',blocked)+(m.engine==='qwen_base'?btn('rightsModel',state.qwenBaseActive?'Остановить и отозвать':'Права на голос','ShieldCheck',k,'',state.busy||state.running&&!state.qwenBaseActive):''):'');return}
 box('model',esc(m.name),`<div class="stack">${hint('Boxes',esc(m.status))}
 <dl class="infoGrid"><dt>Загрузка</dt><dd>${esc(m.size)}</dd><dt>На диске</dt><dd>${esc(m.disk)} МБ</dd><dt>Лицензия</dt><dd>${esc(m.license)}</dd></dl>
 ${m.kind==='voice'&&m.engine==='piper'&&!component('piper-engine')?.available?hint('Info','Для работы этого голоса также установите движок Piper TTS.'):''}
 ${state.running?'<p class="dim small">Установку можно запланировать после текущего перевода.</p>':''}</div>`,
 btn('removeModel','Удалить','Trash2',k,'flat',blocked||m.status==='Не установлено')+btn('verifyModel','Проверить','ShieldCheck',k,'',blocked)+
 (m.available?btn('updateModel','Обновить','RefreshCw',k,'primary',blocked):btn('install',state.running?'Запланировать':'Установить','Download',k,'primary',state.busy||state.planned.includes(k))))
}
Object.assign(actions,{modelInfo,modelTab:k=>{modelTab=k;render()},scan:()=>send('scan'),refresh:()=>send('refresh')})
for(const [a,op] of Object.entries({verifyModel:'verify',updateModel:'update',removeModel:'remove',rightsModel:'rights',selectQwen:'select',previewQwen:'preview',clearQwen:'clear',cancelQwen:'cancel',install:'install',unplan:'unplan'})){
 actions[a]=k=>{closeBox();send('model',[op,k])}
}
