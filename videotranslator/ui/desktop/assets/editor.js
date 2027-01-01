const draft=()=>review
const issue=l=>!l.text.trim()||l.flag
function listPhrases(){
 const d=draft()
 return d.lines.map((l,i)=>[l,i]).filter(([l])=>(!s.only||issue(l))&&(!s.find||[l.src,l.text,tm(l.at)].join(' ').toLowerCase().includes(s.find.toLowerCase()))).map(([l,i])=>`<button class="fragment touch ${s.phrase===i?'current':''}" ${act('line',i)} aria-pressed="${s.phrase===i}"><span class="stampTime tabnums">${tm(l.at)}</span><span class="stretch cut ${!l.text.trim()?'bad':''}">${esc(l.text.trim()||'Введите перевод')}</span>${issue(l)?ic('Flag',15,'warn'):l.skip?ic('VolumeX',16,'dim'):l.text!==l.original?ic('PencilLine',15,'violet'):''}</button>`).join('')||`<div class="center muted small sp">${s.only&&!s.find?'Все замечания проверены':'Нет подходящих реплик'}</div>`
}
function editor(){
 const d=review,n=s.phrase,l=d.lines[n],t=job(d.task),issues=d.lines.filter(issue).length
 return `<div class="stack"><div class="subhead editorTools"><div class="flex wrap gap8">${tag(t?'Задача №'+t.num:'Проверка','warn','Film')}<b>${esc(d.name)}</b><span class="muted small">${esc(d.source)} → ${esc(d.lang)}</span></div><div class="actions">${btn('bulk','Весь текст','AlignLeft','','smallbtn')}${btn('txt','TXT','FileText','','smallbtn')}</div></div>
 <div class="editgrid"><section class="panel editcol stack"><div class="subhead"><h2>Реплики <span class="badge">${d.lines.length}</span></h2>${link('issue','К замечанию','Flag','','warn')}</div>
 <label class="search">${ic('Search',17)}<input data-k="find" type="search" aria-label="Найти реплику" placeholder="Поиск по тексту или времени" value="${esc(s.find)}"></label>
 <div class="between small"><label class="checkrow muted"><input type="checkbox" data-k="only" ${s.only?'checked':''}>Только с замечаниями</label><span class="badge" id="issueCount">${issues}</span></div>
 <div class="fraglist">${listPhrases()}</div></section>
 <section class="stack">${player(d.id,'editor')}<div class="panel pad stack"><div class="between wrap"><h3>Реплика ${n+1} из ${d.lines.length}</h3><span class="tabnums muted small inline">${ic('Clock3',15)} ${tm(l.at)} — ${tm(l.end)}</span></div>
 ${l.flag?`<div class="note warn wrap">${ic('Flag',16)}<span class="stretch">${esc(l.flags.join(' · '))}</span>${link('resolve','Проверено','Check')}</div>`:''}
 <div class="field"><span class="slabel">Оригинал</span><p class="sourceText">${esc(l.src)}</p></div>
 <div class="field"><div class="between"><label for="translation" class="slabel">Перевод</label>${ib('revertLine','Вернуть исходный перевод','Undo2','','',17)}</div>
 <textarea data-k="translation" class="editorText" id="translation" rows="2" placeholder="Введите перевод">${esc(l.text)}</textarea><div id="editError" role="alert" class="bad small" ${!s.editError?'hidden':''}>${esc(s.editError)}</div></div>
 <div class="subhead"><label class="checkrow small"><input data-k="skip" type="checkbox" ${l.skip?'checked':''}>Только субтитры, без озвучки</label><div class="flex gap4">${ib('prevLine','Предыдущая фраза','ChevronLeft','','',19,n===0)}${ib('nextLine','Следующая фраза','ChevronRight','','',19,n===d.lines.length-1)}</div></div>
 ${d.ru?`<div class="flex wrap gap8">${btn("sampleLine","Слушать локально","Play","piper","smallbtn flat")}${btn("sampleLine","Слушать Edge","Play","edge","smallbtn flat")}<small class="dim" data-sound></small></div>`:""}<div class="subhead bottomline">${t?link('cancel','Отменить задачу','',t.id,'muted'):link('go','К переводу','ArrowLeft','home','muted')}
 ${btn('applyText','Применить и озвучить','AudioLines','','primary')}</div>
 </div></section></div></div>`
}
function scrollLine(){let el=$('.fragment.current');if(el){let p=el.parentNode,top=el.getBoundingClientRect().top-p.getBoundingClientRect().top;if(top<0||top+el.offsetHeight>p.clientHeight)p.scrollTop+=top-30}}
function setPhrase(n,error=''){
 s.editError=error;s.phrase=Math.max(0,Math.min(n,draft().lines.length-1));render();scrollLine();if(error)$('#translation').focus()
}
function refreshLines(){const d=draft();$('#issueCount').textContent=d.lines.filter(issue).length;$('.fraglist').innerHTML=listPhrases()}
inps.find=el=>{s.find=el.value;refreshLines()}
inps.translation=el=>{let l=draft().lines[s.phrase];l.text=el.value;$('#caption').textContent=l.text;s.editError='';$('#editError').hidden=true;refreshLines();scrollLine()}
changes.skip=el=>{draft().lines[s.phrase].skip=el.checked;saveLine();refreshLines()}
changes.only=el=>{s.only=el.checked;refreshLines()}

function reviewAction(action,data={}){
 if(review)send('review',{action,token:review.token,...data})
}
function saveLine(){
 if(!review||view!=='editor')return
 const l=review.lines[s.phrase]
 reviewAction('edit',{index:s.phrase,text:l.text,skip:l.skip})
}
function startReview(p){
 const fresh=p.token!==review?.token
 review=p
 for(const l of review.lines)l.flag=l.flags.length>0
 if(fresh){
   s.find='';s.only=false;s.phrase=0;s.editError=''
   s.jobs=s.jobs.map(makeJob)
   if(!opened&&view!=='voices')go('editor')
   else{updateNav();note('Проверьте перевод в редакторе.')}
 }else{
   closeBox(false);s.editError='';render()
 }
}
function bulk([src,body]){
 box('bulk','Весь текст перевода',`<div class="stack bulkReview">
 <div class="note">${ic('PencilLine',18,'violet')}<p class="small">Правьте текст под строкой «ПЕРЕВОД». Сохраните заголовки, время и номера реплик.</p></div>
 <details><summary class="slabel">Исходный текст</summary>
 <textarea readonly rows="5" aria-label="Оригинал целиком">${esc(src)}</textarea></details>
 <div class="field"><div class="between wrap gap8"><label for="allText" class="slabel">Перевод</label>
 <div class="flex wrap gap8">${btn('readBulk','Загрузить TXT','FolderOpen','','smallbtn flat')}${btn('saveBulk','Сохранить TXT','Download','','smallbtn flat')}</div></div>
 <textarea spellcheck="false" id="allText" class="editorText" rows="12" aria-label="Весь перевод">${esc(body)}</textarea></div></div>`,
 btn('close','Отмена')+btn('useText','Применить к репликам','Check','','primary'),'wide','#allText')
}
let saveDelay
const inputTranslation=inps.translation
inps.translation=el=>{
 inputTranslation(el)
 clearTimeout(saveDelay)
 const session=review,n=s.phrase
 saveDelay=setTimeout(()=>{if(review===session&&n===s.phrase)saveLine()},250)
}
changes.translation=()=>{clearTimeout(saveDelay);saveLine()}
Object.assign(actions,{
 line:n=>setPhrase(+n),prevLine:()=>setPhrase(s.phrase-1),nextLine:()=>setPhrase(s.phrase+1),
 revertLine:()=>{const l=review.lines[s.phrase];l.text=l.original;saveLine();setPhrase(s.phrase)},
 resolve:()=>{review.lines[s.phrase].flag=false;setPhrase(s.phrase)},
 issue:()=>{
   let i=review.lines.findIndex((l,i)=>i>s.phrase&&issue(l))
   if(i<0)i=review.lines.findIndex(issue)
   if(i<0)return note('Замечаний нет.')
   s.find='';setPhrase(i)
 },
 bulk:()=>reviewAction('bulk'), useText:()=>reviewAction('applyBulk',{text:$('#allText').value}),
 txt:()=>box('txt','Правка перевода в TXT','<div class="stack"><p>Сохраните реплики с номерами, временем и исходным текстом. После правки загрузите этот файл обратно.</p>'+btn('saveTxt','Сохранить перевод','Download')+btn('loadTxt','Загрузить исправленный TXT','FolderOpen')+'</div>',finishBox('Закрыть')),
 saveTxt:()=>{closeBox();reviewAction('save')},loadTxt:()=>{closeBox();reviewAction('import')},
 readBulk:()=>reviewAction('readBulk'), saveBulk:()=>reviewAction('saveBulk',{text:$('#allText').value}),
 applyText:()=>{saveLine();reviewAction('finish')},
 sampleLine:engine=>playSample(engine,'',review.lines[s.phrase].text,'1.00',review.token)
})
