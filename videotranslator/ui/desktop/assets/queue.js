const phases=['Распознавание','Перевод','Озвучка','Сборка'],statuses={qwen:['Нужен перевод','warn','Languages'],run:['В работе','violet','AudioLines'],wait:['В очереди','muted','Clock3'],edgewait:['Ожидание соединения','warn','Clock3'],edgepause:['Приостановлено','muted','CircleStop'],review:['Нужна проверка','warn','PencilLine'],done:['Готово','good','CircleCheck'],error:['Ошибка','bad','CircleAlert'],stop:['Отменено','muted','CircleStop'],resume:['Прервано','warn','History']}
function status(t){return tag(...statuses[t.state])}
function meter(t){return `<div class="meter ${t.state}" role="progressbar" data-progress="${esc(t.id)}" aria-label="Прогресс этапа" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${t.pct}"><i style="width:${t.pct}%"></i></div>`}

function phaseNames(t){
 const style=t.row?.subtitles||t.subtitles
 return style?.mode==='orig'?[phases[0],phases[1],'Субтитры',phases[3]]:phases
}
function makeJob(t,i){
 const row=t.rows.find(r=>r.is_current)||t.rows[Math.max(0,t.file_index-1)]||t.rows[0]
 const mode={WAITING_EXTERNAL_TRANSLATION:'qwen',running:'run',queued:'wait',waiting_edge_tts:'edgewait',paused_edge_tts:'edgepause',interrupted:'resume',completed:'done',failed:'error',cancelled:'stop'}
 return {...t,id:t.task_id,num:i+1,row,voice:row?.voice||t.voice,state:review&&review.task===t.task_id?'review':mode[t.status]||'error',
  err:t.rows.find(r=>r.last_error)?.last_error||t.status_text,pct:t.progress,
  stage:t.progress>=88?3:t.progress>=53?2:t.progress>=30?1:0}
}
const titleOf=t=>esc(t.row?.input_name||t.current_file)
function railJob(t){return `<button class="railjob stack-sm" ${act('go','queue')}><span class="between small"><b class="violet">${t.state==='review'?'Проверить текст':phaseNames(t)[t.stage]}</b>${ic('ChevronRight',15,'dim')}</span><span class="small ellipsis muted">${titleOf(t)}</span>${meter(t)}</button>`}
function steps(t){return `<div class="steps">${phaseNames(t).map((p,i)=>{let c=i<t.stage||t.state==='done'?'done':i===t.stage?'now '+t.state:'';return `<div class="step ${c}"><span class="stepnum">${c==='done'?ic('Check',16):i+1}</span>${p}</div>`}).join('')}</div>`}

function currentJob(t){
 const check=t.state==='review'
 return `<article class="panel pad stack gap20 activeJob"><div class="subhead"><div class="flex wrap"><h2>Задача №${t.num}</h2>${status(t)}</div>${link('details','Подробности','ListChecks',t.id)}</div>
 <div class="activeline">${art(t.row?.id||'')}<div class="stack"><div class="stack-sm gap4"><span class="small dim">Видео ${t.file_index||1} из ${t.files_total} · ${esc(t.language)} · ${esc(t.voice)}</span><h2>${titleOf(t)}</h2></div>
 ${check?hint('PencilLine','Озвучка начнётся после проверки реплик. Следующие задачи подождут.','warn'):`<div class="stack-sm"><div class="between"><strong class="violet">${phaseNames(t)[t.stage]}</strong><b class="tabnums">${t.pct}%</b></div>${meter(t)}</div><span class="dim small">${esc(t.status_text)}</span>`}</div></div>
 ${steps(t)}
 <div class="subhead bottomline">${btn('cancel',state.cancel?'Отмена…':'Отменить','CircleStop',t.id,'flat smallbtn',state.cancel)}
 ${check?btn('reviewJob','Открыть редактор','PencilLine',t.id,'primary'):switchButton(t)+link('jobLogs','Журнал задачи','ScrollText',t.id)}</div></article>`
}
function switchButton(t){
 return t.rows.some(r=>r.can_switch_voice)?btn('switchVoice','Сменить голос','AudioLines',t.id,'smallbtn'):''
}
function jobButton(t){
 let id=t.id
 if(t.state==='qwen')return btn('qwen','Перевод с ИИ','Languages','','primary smallbtn')
 if(t.state==='edgewait')return switchButton(t)+btn('pauseEdge','Приостановить','CircleStop',id,'smallbtn')+btn('retry','Повторить сейчас','RotateCcw',id,'smallbtn')
 if(t.state==='edgepause')return switchButton(t)+btn('resume','Продолжить','Play',id,'primary smallbtn')
 return t.state==='done'?btn('openFolder','Открыть папку','FolderOpen',id,'smallbtn'):t.state==='review'?btn('reviewJob','К тексту','PencilLine',id,'primary smallbtn'):t.state==='error'||t.state==='stop'?switchButton(t)+btn('retry','Повторить','RotateCcw',id,'smallbtn'):t.state==='resume'?switchButton(t)+btn('resume','Продолжить','Play',id,'primary smallbtn'):switchButton(t)
}
function jobRow(t){return `<div class="jobrow">${art(t.row?.id||'','thumb')}<button class="nameblock stack-sm gap4" ${act('details',t.id)}><strong class="jobname">${titleOf(t)}</strong><span class="desc">№${t.num} · ${t.files_total} видео · ${esc(t.language)} · ${esc(t.created_at)}</span>${t.state==='error'?`<small class="bad">${esc(t.err)}</small>`:t.state==='resume'?`<small class="warn">${phaseNames(t)[t.stage]} · ${t.pct}% · прогресс сохранён</small>`:['edgewait','edgepause'].includes(t.state)?`<small class="warn">${esc(t.status_text)}</small>`:''}</button>${status(t)}<div class="actions">${jobButton(t)}${ib('details','Подробности задачи №'+t.num,'ChevronRight',t.id)}</div></div>`}
function queue(){
 const t=active(),rest=s.jobs.filter(x=>x!==t).sort((a,b)=>{let ap=['wait','resume','edgewait'].includes(a.state),bp=['wait','resume','edgewait'].includes(b.state);return ap&&bp?a.num-b.num:bp-ap}),items=rest.filter(x=>s.jobFilter==='all'||(s.jobFilter==='attention'?['error','stop','resume','qwen','edgepause'].includes(x.state):s.jobFilter==='wait'?['wait','edgewait'].includes(x.state):x.state===s.jobFilter))
 return `<div class="stack-lg"><div class="subhead"><span class="muted small inline">${ic('ListOrdered',17)}После распознавания откроется окно перевода. Пока вы работаете с текстом, очередь продолжится.</span>${btn('go','Новый перевод','Languages','home',t?'':'primary')}</div>
 ${t?currentJob(t):''}<div class="between small muted"><span>${esc(state.message)}</span>${!t&&s.jobs.some(x=>x.state==="wait")?link("resume","Запустить очередь","Play"):""}</div>
 <section class="stack"><div class="toolbar">${chips('filterJobs',[['all','Все'],['wait','В очереди'],['attention','Требуют внимания'],['done','Готовые']],s.jobFilter)}${s.jobs.some(x=>["error","stop","done"].includes(x.state))?link("clearDone","Очистить историю","Archive","","muted"):""}</div>
 <div class="panel">${items.map(jobRow).join('')||empty('Inbox',s.jobs.length?'Здесь пока нет задач':'Очередь пуста',s.jobFilter==='all'?'Добавьте видео на экране перевода.':'Попробуйте другой фильтр.',s.jobFilter==='all'?btn('go','К переводу','Languages','home'):btn('filterJobs','Все задачи','','all'))}</div></section></div>`
}

let detailId=''
function details(id){
 const t=job(id);if(!t)return
 detailId=id
 const output=t.row?.subtitles||t.subtitles||{mode:'dub'}
 const result=captionModes.find(([mode])=>mode===output.mode)?.[1]||capHead(output)
 const body=`<div class="stack">
 <div class="subhead">${status(t)}<span class="muted small">${esc(t.created_at)} · Готово ${t.succeeded} из ${t.files_total}</span></div>
 <div class="stack-sm"><div class="between"><b>${esc(t.status_text)}</b><span>${t.pct}%</span></div>${meter(t)}</div>
 <dl class="infoGrid">${[['Язык',t.language],['Результат',result],['Звук',t.voice],['Распознавание',t.model],['Сохранение',t.output_dir],['Начало',t.started_at],['Завершение',t.finished_at],['Файл журнала',t.log_path]].map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl>
 <div class="hr"></div><h3>Видео в задаче</h3><div>${t.rows.map((r,i)=>`<div class="line"><div class="stretch stack-sm gap4"><b class="small" title="${esc(r.input_path)}">${esc(r.input_name)}</b><span class="dim small">${esc(r.elapsed)} · ${esc(r.status_label)}</span>${r.last_error?`<span class="bad small">${esc(r.last_error)}</span>`:r.wait_detail?`<span class="warn small">${esc(r.wait_detail)}</span>`:''}${r.out?link('expand',esc(r.output_name),'Play',r.out):''}${r.can_rebuild?link('rebuild','Собрать заново','Captions',i):''}</div>${ib('expand','Смотреть оригинал','Video',r.id)}</div>`).join('')}</div>
 <div class="between wrap">${link('jobLogs','Журнал задачи','ScrollText',id)}${t.succeeded?link('subtitles','Папка субтитров','Captions'):''}${link('nativeDetails','Отдельное окно','Maximize',id)}</div></div>`
 const evidence=t.task_diagnostics?btn('taskDiagnostics','Диагностика ZIP','Download',id):''
 const foot=t.status==='running'?btn('cancel','Отменить задачу','CircleStop',id,'flat',state.cancel):btn('removeJob','Убрать запись','Trash2',id,'flat')
 box('details','Задача №'+t.num,body,foot+evidence+jobButton(t),'wide')
}
function task(op,id){
 const t=job(id);if(!t)return
 closeBox()
 send('task',[op,id,t.status])
}
function updateJobs(rows){
 s.jobs=rows.map(makeJob)
 updateNav()
 if(view==='queue')render()
 if(view==='home'){

   const b=$('.launch');if(b)b.outerHTML=new DOMParser().parseFromString(options(),'text/html').querySelector('.launch').outerHTML
 }
 if(opened==='details'){
   const scroll=$('.dc',$dlg).scrollTop,focus=ident(document.activeElement)
   if(!job(detailId))return closeBox()
   details(detailId);$('.dc',$dlg).scrollTop=scroll
   if(focus)$(focus,$dlg)?.focus({preventScroll:true})
 }
}
function chooseSwitchVoice(id){
 const t=job(id);if(!t)return
 const rows=t.rows.filter(r=>r.can_switch_voice)
 const voices=(catalog.items||[]).filter(v=>v.kind==='voice'&&v.available).flatMap(v=>Object.entries(v.choices||{}).map(([id,label])=>[id,label+(v.engine==='silero'?' (только некоммерческое использование)':'')]))
 if(!rows.length)return note('Состояние задания изменилось.')
 if(!voices.length)return note('Сначала установите локальный голос в разделе «Модели».')
 const body=`<div class="stack gap20">${field('Видео',pick('switchFile',rows.map(r=>[r.file_index,r.input_name]),rows[0].file_index,'Видео'))}${field('Локальный голос',pick('switchLocal',voices,voices[0][0],'Локальный голос'))}${field('Режим',pick('switchMode',[['remaining','Озвучить оставшиеся реплики'],['all','Переозвучить все реплики']], 'remaining','Режим'))}${hint('Info','При сохранении пригодных реплик Edge в видео могут звучать два разных голоса. Если старый кэш отсутствует, фраза будет создана локально. Перевод текста сохранится.','warn')}</div>`
 box('switchVoice','Сменить голос',body,btn('close','Отмена')+btn('applySwitchVoice','Сменить и продолжить','AudioLines',id,'primary'))
}
function applySwitchVoice(id){
 const t=job(id);if(!t||opened!=='switchVoice')return
 const index=Number($('[data-k="switchFile"]',$dlg).value),voice=$('[data-k="switchLocal"]',$dlg).value,mode=$('[data-k="switchMode"]',$dlg).value
 if(!t.rows.some(r=>r.file_index===index&&r.can_switch_voice)){closeBox();return note('Состояние задания изменилось.')}
 closeBox()
 send('task',['switchVoice',id,t.status,index,voice,mode])
}
Object.assign(actions,{
 switchVoice:chooseSwitchVoice,applySwitchVoice,
 details,taskDiagnostics:id=>{closeBox();send('exportDiagnostics',id)},rebuild:i=>{closeBox();send('qwen',[detailId,+i])},subtitles:()=>send('subtitles'),filterJobs:v=>{s.jobFilter=v;render()},reviewJob:()=>go('editor'),
 jobLogs:v=>{s.logTask=v;s.level='all';s.term='';go('logs')},
 cancel:v=>confirmBox('Отменить задание?','Обработка текущего задания остановится. Уже готовые видео останутся в папке результата.','stopJob',v,'Отменить задачу','danger'),
 stopJob:v=>{if(job(v)?.status==='running')task('cancel',v);else closeBox()},
 removeJob:v=>confirmBox('Убрать задание из очереди?','Исходные видео и результаты останутся на диске.','removeConfirmed',v,'Убрать','danger'),
 removeConfirmed:v=>task('remove',v),retry:v=>task('retry',v),pauseEdge:v=>task('pauseEdge',v),
 resume:v=>v?task('retry',v):send('resume'),openFolder:v=>task('folder',v),nativeDetails:v=>task('details',v),
 clearDone:()=>box('clearDone','Очистить историю','<p>Какие записи убрать из очереди? Видео и файлы журнала останутся на диске.</p><div class="stack sp">'+btn('history','Только готовые','CircleCheck','completed','',!s.jobs.some(t=>t.state==='done'))+btn('history','Готовые, отменённые и с ошибками','Trash2','all','danger')+'</div>',btn('close','Отмена')),
 history:v=>{closeBox();send('history',v)}
})
