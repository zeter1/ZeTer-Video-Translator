// The host owns identifiers, button eligibility, dialogs and all filesystem actions.
const exchangeHelp={
 'Обновить':['RefreshCw','Заново прочитать состояние видео и сохранённых переводов с диска.'],
 'Показать завершённые':['History','Открыть историю готовых и скрытых заданий или вернуться к активным.'],
 'Удалить выбранные':['X','Убрать задания из списка без удаления видео, переводов или очереди озвучки.'],
 'Вернуть в список':['History','Восстановить скрытые незавершённые задания.'],
 'Очистить завершённые':['ListChecks','Вернуться к активным заданиям. Готовые видео останутся в истории.'],
 'Лимиты и термины':['SlidersHorizontal','Настроить размер частей и добавить имена или термины для точного перевода.'],
 'Скачать задание на перевод Qwen':['Download','Сохранить текст и инструкцию для Qwen. Для длинного видео получится ZIP с отдельными файлами MD.'],
 'Скачать задание на перевод ChatGPT/CODEX':['Download','1. Скачайте задание в ZIP.\n2. Не распаковывая, прикрепите архив целиком в новый чат ChatGPT/CODEX и отправьте.\n3. Скачайте выданный ZIP с переводом.\n4. Загрузите его кнопкой «Загрузить выполненное задание».'],
 'Открыть Qwen':['Languages','Открыть Qwen в браузере. В новом чате прикрепите один файл MD и отправьте его сами.'],
 'Открыть ChatGPT':['Languages','Откройте ChatGPT и прикрепите скачанный ZIP целиком. Распаковывать и отправлять части отдельно не нужно.'],
 'Скачать недостающие задания':['Download','Создать задание только для реплик без перевода. Старые ответы сохранены.'],
 'Разбить мельче':['ListChecks','Уменьшить оставшиеся части, если ответ обрезан. Загрузите в чат новые задания.'],
 'Загрузить выполненное задание':['FolderOpen','Выберите ZIP с готовым переводом ChatGPT или один/несколько JSON от Qwen. Программа проверит все ответы и покажет сводку до сохранения.'],
 'Вставить JSON из буфера обмена':['Captions','Скопируйте блок кода из чата. Здесь можно вставить его без сохранения файла.'],
 'Исправить текст':['PencilLine','Открыть оригинал и перевод рядом. После изменения исходной реплики переведите её заново.'],
 'Проверить в другой нейросети':['ShieldCheck','Выгрузить оригинал и перевод для повторной проверки. Вы сможете сравнить варианты.'],
 'Вернуть версию':['History','Вернуться к предыдущему тексту. История сохранится, перевод нужно будет подтвердить снова.'],
 'Озвучить и собрать':['Play','Подтвердить текст выбранного видео. Программа озвучит его и соберёт MP4 на компьютере.']
}
const appHelp={
 pick:'Добавить видео с компьютера. Исходные файлы останутся на месте.',
 pickFolder:'Добавить в список поддерживаемые видео из выбранной папки.',
 launch:'Распознать речь локально. Когда текст будет готов, откроется окно перевода.',
 qwen:'Продолжить со своего шага. Сохранить задание, загрузить ответы или подтвердить озвучку.',
 speechModels:'Выбрать, установить или проверить модели распознавания речи.',
 folder:'Указать папку, в которую программа запишет готовое видео.',
 scan:'Сравнить установленные компоненты с проверенными версиями из каталога.',
 updateModel:'Обновить эту модель после подтверждения загрузки.',
 verifyModel:'Проверить целостность файлов без переустановки.',
 modelInfo:'Посмотреть назначение, размер и условия установки компонента.',
 refresh:'Заново прочитать список установленных компонентов.',
 sync:'Узнать, как программа помещает перевод в паузы и сохраняет речь целиком.',
 mode:'Выбрать автоматическую настройку или задать язык и качество распознавания вручную.'
}
function markHelp(event){
 const b=event.target.closest('button[data-a]')
 if(!b)return
 if(b.dataset.a==='exAction'){
   const description=b.closest('[data-tip]')?.dataset.tip
   const target=$('#exchangeHelp')
   if(target&&description)target.textContent=description
 }else if(!b.title){
   const help=appHelp[b.dataset.a]
   if(help)b.title=help
 }
}
document.addEventListener('pointerover',markHelp)
document.addEventListener('focusin',markHelp)
function exchangeKeys(){return $$('[data-job]:checked',$dlg).map(el=>el.dataset.job)}
let exchangeHistory=false,lastExchange=null
function showExchange(p){
 lastExchange=p
 if(opened==='captions'&&captionDialog?.exchange){captionDialog.exchange=p;return}
 if(opened&&opened!=='exchange'){
   note('Речь распознана. Откройте «Перевод с ИИ» в разделе «Задачи».')
   return
 }
 exchangeHistory=Boolean(p.history)
 const prev=opened==='exchange'?ident(document.activeElement):''
 const scroll=$('.exTable')?.scrollTop||0
 const stage=Number(p.title.match(/^Шаг (\d+)/)?.[1]||0)
 const action=(label,primary=false)=>{
   const [icon,desc]=exchangeHelp[label]||['Info',label]
   const off=p.disabled.includes(label)
   let tip=desc
   if(off)tip=p.busy?'Дождитесь окончания обработки.':!p.rows.length?'Сначала выберите видео и распознайте речь.':
     label==='Вернуть версию'?'Выберите одно видео с сохранённой историей.':
     label==='Озвучить и собрать'?'Выберите одно ожидающее видео с полным переводом.':
     label==='Исправить текст'?'Выберите одно видео.':
     label.startsWith('Проверить')?'Сначала загрузите все реплики.':'Эта команда нужна, когда остались непереведённые реплики.'
   if(label==='Скачать недостающие задания'&&!p.busy){
     const rows=p.rows.filter(r=>r.selected)
     let total=0,done=0
     for(const r of rows){
       const [a,b]=String(r.cells[4]).split(' из ').map(Number)
       done+=a;total+=b
     }
     tip=!rows.length?'Выберите видео. Эта кнопка создаёт задание только для реплик без перевода.':
         done===total?'Все реплики уже переведены. Дополнительное задание не нужно. Перейдите к проверке на шаге 4.':
         !done?'Ответы пока не загружены. Если они у вас есть, загрузите их на шаге 3. После этого здесь можно получить задание только на пропущенные реплики.':
         `Переведено ${done} из ${total} реплик. В новое задание войдут только пропущенные реплики (${total-done}). Готовый перевод сохранится. Если есть ещё ответы, сначала загрузите их на шаге 3.`
   }
   if(['Удалить выбранные','Вернуть в список','Очистить завершённые','Скачать задание на перевод ChatGPT/CODEX'].includes(label))tip=desc
   if(label==='Озвучить и собрать'&&p.assembly&&p.assembly!=='Озвучить и собрать'&&!off)tip='Посмотреть перевод на кадре и проверить настройки перед сборкой.'
   const shown=label==='Озвучить и собрать'&&p.assembly?p.assembly:label==='Показать завершённые'&&p.history?'Показать активные':label
   return `<span class="exControl" data-tip="${esc(tip)}" title="${esc(tip)}"><button type="button" class="btn ${primary&&!off?'primary':''}" ${act('exAction',label)} aria-describedby="exchangeHelp" aria-disabled="${off}">${ic(icon,16)}${esc(shown)}</button></span>`
 }
 const headings=['Видео','Длина','Языки','Части','Реплики','Перевод','Сборка']
 const rows=p.rows.map(r=>`<tr class="${r.selected?'picked':''}">${r.cells.map((val,i)=>`<td>${i===0?`<label class="inline"><input type="checkbox" data-job="${esc(r.id)}" ${r.selected?'checked':''} ${p.busy?'disabled':''}><b class="ellipsis" title="${esc(val)}">${esc(val)}</b></label>`:i===5?tag(esc(val),val==='Проверьте текст'||val==='Подтверждено'?'good':val==='Частично'?'warn':'violet'):esc(val)}</td>`).join('')}</tr>`).join('')
 const body=`<section class="stack exBody">
 <div class="exLead">${ic('Languages',24,'violet')}<div class="stretch stack-sm gap4"><strong>${esc(p.busy?'Обработка…':p.title)}</strong><p class="small muted">${esc(p.tip)}</p></div></div>
 <div class="subhead wrap"><h3>${p.history?'История':'Видео'} · ${p.rows.length}</h3><div class="flex wrap gap8">${action('Лимиты и термины')}${action('Обновить')}</div></div>
 <div class="flex wrap gap8">${action('Показать завершённые')}${p.history?action('Вернуть в список')+action('Очистить завершённые'):action('Удалить выбранные')}<span class="dim small">${p.hidden?'В истории: '+p.hidden:''}</span></div>
 ${rows?`<div class="exTable"><table><thead><tr>${headings.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>`:p.busy?'':p.history?empty('History','История пуста','Готовые и скрытые задания появятся здесь.'):empty('Clapperboard','Нет активных заданий','Можно открыть историю или добавить видео на главном экране.',btn('exStart','Выбрать видео','FolderOpen','','primary'))}
 <div class="between wrap"><div class="dim small" role="status">${esc(p.hint)}</div>
 ${!p.busy&&(p.history?p.rebuild:!p.disabled.includes('Озвучить и собрать'))?btn('captionPreview',p.history?'Собрать заново':'Предпросмотр и оформление','Captions','',p.history?'primary':'flat'):''}</div>
 ${p.history?'':p.groups.map(([name,labels],i)=>`<div class="exLine ${stage===i+1?'current':''}"><strong><span>${i+1}</span>${esc(name.slice(1).trim())}</strong><div class="exActions">${labels.map((label,j)=>action(label,stage===i+1&&(i===0||i===2&&j===0||i===3&&j===3||i===1&&j===(p.title.includes('Qwen')?0:1)))).join('')}</div></div>`).join('')}
 </section>`
 box('exchange','Перевод с ИИ',body,`<div class="inline stretch small muted">${ic('Info',17,'violet')}<span id="exchangeHelp" aria-live="polite">ChatGPT/CODEX: загрузите полученный ZIP кнопкой «Загрузить выполненное задание». Qwen: выберите или перетащите JSON.</span></div>${finishBox('Закрыть')}`,'exchange',prev)
 if($('.exTable'))$('.exTable').scrollTop=scroll
}
document.addEventListener('dragover',e=>{
 e.preventDefault()
 e.dataTransfer.dropEffect=opened==='exchange'&&!exchangeHistory&&e.target.closest('dialog.exchange')?'copy':'none'
})
document.addEventListener('drop',async e=>{
 e.preventDefault()
 if(opened!=='exchange'||exchangeHistory||!e.target.closest('dialog.exchange'))return
 const files=[...e.dataTransfer.files]
 try{
   if(!files.length||files.length>500||files.some(f=>!f.name.toLowerCase().endsWith('.json')||f.size>2000000)||
      files.reduce((n,f)=>n+f.size,0)>6000000)throw Error()
   const decoder=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true})
   const data=await Promise.all(files.map(async f=>decoder.decode(await f.arrayBuffer())))
   if(JSON.stringify(data).length>12000000)throw Error()
   if(opened==='exchange')send('exchange',['drop',data])
 }catch{
   $('#exchangeHelp').textContent='Нужны файлы JSON в UTF-8. Большие группы загрузите кнопкой «Загрузить выполненное задание».'
 }
})
actions.captionPreview=()=>send('exchange',['captionPreview',exchangeKeys()])
actions.exAction=(name,b)=>{
 if(b.getAttribute('aria-disabled')==='true')return
 if(name==='Озвучить и собрать'&&lastExchange.assembly&&lastExchange.assembly!==name)return actions.captionPreview()
 send('exchange',[name,exchangeKeys()])
}
actions.exStart=()=>{closeBox();go('home');send('pick')}
$dlg.addEventListener('change',e=>{if(e.target.matches('[data-job]'))send('exchange',['select',exchangeKeys()])})
$dlg.addEventListener('click',e=>{
 const tr=e.target.closest('.exTable tbody tr')
 if(!tr||e.target.closest('label,input'))return
 const id=$('[data-job]',tr).dataset.job
 send('exchange',['select',[id]])
})
