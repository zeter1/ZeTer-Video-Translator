const levels={error:['Ошибка','bad','CircleAlert'],warn:['Внимание','warn','TriangleAlert'],info:['Событие','blue','Info'],good:['Готово','good','CircleCheck']}
function logRows(){
 const q=s.term.toLowerCase(),selected=s.events.filter(e=>(s.level==='all'||e[1]===s.level)&&(s.logTask==='all'||e[3]===s.logTask)&&(!q||e.join(' ').toLowerCase().includes(q)))
 return selected.map(e=>{let [when,lev,msg,id]=e,[name,c,i]=levels[lev];return `<article class="event"> <time class="dim small">${when}</time>${ic(i,18,c)}<div class="stretch stack-sm gap4"><p class="small muted">${esc(msg)}</p></div>${id&&job(id)?link('details','Задача №'+(job(id)?.num||id),'',id):''}${tag(name,c)}</article>`}).join('')||empty('ScrollText','Событий нет',s.events.length?'Попробуйте другие условия поиска.':'Здесь появятся сообщения во время перевода.',s.events.length?btn('allLogs','Сбросить фильтры'):'')
}
function journal(){
 const ids=[...new Set([...s.events.map(e=>e[3]),s.logTask].filter(id=>id&&id!=='all'))]
 return `<div class="stack"><div class="toolbar"><label class="search">${ic('Search')}<input type="search" data-k="term" placeholder="Поиск по событиям" aria-label="Поиск по событиям" value="${esc(s.term)}"></label>${pick('logTask',[['all','Все задачи'],...ids.map(id=>[id,job(id)?'Задача №'+job(id).num:'Архив · '+id.slice(-8)])],s.logTask,'Задачи в журнале')}${btn('exportDiagnostics','Диагностика ZIP','Download')}${btn('clearLogs','Очистить','Trash2','','flat',!s.events.length)}</div>
 ${chips('logLevel',[['all','Все'],['error','Ошибки'],['warn','Предупреждения'],['good','Успешные'],['info','Сообщения']],s.level)}
 <div class="panel" id="logRows">${logRows()}</div>
 <div class="muted small inline">${ic('Info',16)}На экране до 2 000 последних событий. Очистка оставляет файлы журналов на диске.</div></div>`
}
inps.term=el=>{s.term=el.value;$('#logRows').innerHTML=logRows()}
function settings(){return `<div class="prefwrap">
 <section class="panel pad stack"><h2 class="inline">${ic('Palette',21,'violet')}Оформление и уведомления</h2><div>${mark('light','Светлая тема',s.light)}${mark('notify','Показывать уведомления',s.notify,'Все сообщения останутся под значком колокольчика.')}</div></section>
 <section class="panel pad stack"><h2 class="inline">${ic('Languages',21,'violet')}Перевод и озвучка</h2><p class="muted small">Речь распознаётся на компьютере. Сохраните задание, переведите его в новом чате и загрузите ответ. Озвучка начнётся только после вашего подтверждения.</p>${btn('qwen','Перевод с ИИ','Languages')}<div class="subhead">${link('goDict','Словарь произношения','BookOpen')}${link('go','Выбор голоса','Mic','voices')}</div></section>
 <section class="panel pad stack"><h2 class="inline">${ic('Folder',21,'violet')}Хранение данных</h2><p class="muted small">Фактические пути, известные старые папки, размеры и предварительный просмотр. Перенос данных требует отдельной проверки.</p>${btn('storageInfo','Открыть хранилище','Folder')}</section>
 <section class="panel pad stack"><h2 class="inline">${ic('Boxes',21,'violet')}Компоненты</h2><div>${mark('check','Проверять обновления при запуске',s.check,'Проверять версию программы на GitHub, модели и голоса. Для найденного Node.js запрашивать версию на nodejs.org. Установка только с вашего согласия.')}</div>${link('go','Управление моделями','Boxes','models')}</section>
 <div class="muted small">${state.saveError?'Не удалось сохранить настройки. Проверьте права на запись.':'Параметры применяются сразу. Уже созданные задачи сохраняют свои настройки.'}</div></div>`}
function about(){
 const goTo=(t,u)=>`<button class="contact" ${act("link",u)}><span>${t}</span>${ic('ArrowUpRight',14)}</button>`
 const contacts=[['Почта','zeter11@gmail.com','mailto:zeter11@gmail.com'],['Telegram','@zeter1','https://t.me/zeter1'],['Telegram-группа','@zeterchat','https://t.me/zeterchat'],['Сайт','dkoles.com','https://dkoles.com/']]
 const social=[['LinkedIn','https://www.linkedin.com/in/zeter/'],['Facebook','https://www.facebook.com/zeter1'],['ВКонтакте','https://vk.ru/zeter1'],['Instagram','https://www.instagram.com/zeter1992/'],['TenChat','https://tenchat.ru/zeter'],['X','https://x.com/zeter1'],['Threads','https://www.threads.com/@zeter1992'],['Одноклассники','https://ok.ru/zeter1']]
 return `<section class="panel pad about stack-lg"><div class="flex wrap"><div class="aboutLogo">${brand(47)}</div><div class="stack-sm gap4"><div class="flex gap8 wrap"><h2>ZeTer Video Translator</h2>${tag(esc(s.version),'violet')}</div><span class="muted small">Перевод и озвучка видео для Windows</span></div></div>
 <div class="stack-sm"><div class="flex wrap gap8">${btn('checkRelease','Проверить обновления','RefreshCw','','',state.checkingRelease)}${link('releases','Открыть GitHub Releases','ArrowUpRight')}</div><span class="muted small" role="status">${esc(state.releaseStatus||'')}</span></div>
 <p class="muted">Распознаёт речь, переводит видео и озвучивает его с учётом пауз. Поддерживает очередь задач, проверку реплик, локальные голоса и субтитры.</p><div class="inline wrap small"><span class="muted">Разработчик</span>${goTo('Дмитрий Колесниченко · GitHub','https://github.com/zeter1')}</div>
 <div class="hr"></div><div class="contacts"><section><h3>Контакты для связи</h3><div class="pair">${contacts.map(([l,t,u])=>`<div class="stack-sm gap4"><span class="dim small">${l}</span>${goTo(t,u)}</div>`).join('')}</div></section><section><h3>Социальные сети</h3><div class="pair">${social.map(([t,u])=>goTo(t,u)).join('')}</div></section></div></section>`
}

function noticeCard([title,text,time,dir,id,kind,action]){
 const [symbol,color]=kind==='success'?['CircleCheck','good']:kind==='warning'?['CircleAlert','warn']:['Info','violet']
 return `<article class="line start alertRow">
  ${ic(symbol,21,color)}
  <div class="stack-sm stretch gap4"><div class="between"><strong>${esc(title)}</strong>
  <time class="dim small">${esc(time)}</time></div>
  <span class="small muted">${esc(text).replaceAll('\n','<br>')}</span>
  ${dir?link('noticeDir','Открыть папку','',id):''}
  ${action?link('acceptNotice',esc(action),'',id):''}</div>
  ${ib('dismiss','Убрать из списка','X',id,'',17)}</article>`
}
function bell(){
 unread=false;updateNav()
 box('bell','Уведомления',notices.length?notices.map(noticeCard).join(''):empty('Bell','Новых уведомлений нет','Здесь появятся сообщения о ходе работы.'),(notices.length?link('read','Очистить уведомления','Trash2'): '')+btn('go','Задачи','ListVideo','queue'))
}
changes.logTask=el=>{s.logTask=el.value;$('#logRows').innerHTML=logRows()}
Object.assign(actions,{
 bell,read:()=>{closeBox();send('read')},noticeDir:v=>send('noticeDir',v),dismiss:id=>send('dismiss',id),
 checkRelease:()=>send('checkRelease'),releases:()=>send('releases'),storageInfo:()=>send('storageInfo'),
 acceptNotice:id=>{const item=notices.find(n=>n[4]===id);closeBox();send('acceptNotice',id);if(item&&item[5]!=='update')go('models')},
 goDict:()=>{s.library='dict';go('voices')},
 logLevel:k=>{s.level=k;render()},allLogs:()=>{s.level='all';s.term='';s.logTask='all';render()},
 clearLogs:()=>confirmBox('Очистить журнал?','Сообщения исчезнут с экрана. Файлы журнала сохранятся.','doClear','','Очистить','danger'),
 exportDiagnostics:()=>send('exportDiagnostics'),
 doClear:()=>{closeBox();send('clearLog')}
})
