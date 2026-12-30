function emptyFiles(){return `<div class="drop">${empty('Clapperboard','Выберите видео для перевода','Добавьте один ролик или сразу всю папку.',`<div class="flex wrap gap8">${btn('pick','Выбрать видео','FolderOpen','','primary')}${btn('pickFolder','Добавить папку','FolderOpen')}</div>`)}<small class="dim">MP4, MOV, MKV, AVI, WebM, TS, FLV</small></div>`}

function guide(){
 const waiting=s.jobs.some(t=>t.state==='qwen'), work=active(), ready=s.jobs.some(t=>t.state==='done')
 const stage=waiting?2:s.files.length?1:work?work.stage>1?3:1:ready?3:0
 const copy=waiting?'Речь распознана. Сохраните задание для своего чата и верните ответ в программу.':s.files.length?'Проверьте язык и папку результата. Нажмите «Распознать речь».':work?'Идёт обработка. Программа подскажет следующий шаг.':ready?'Видео готово. Перейдите в задачи, чтобы открыть папку результата.':'После распознавания откроется окно перевода. Вы сами выбираете чат и передаёте ему только текст.'
 return `<section class="panel pad stack helper" aria-live="polite"><div class="steps">${['Видео','Речь в текст','Перевод','Озвучка и MP4'].map((t,i)=>`<div class="step ${i<stage?'done':i===stage?'now':''}"><span class="stepnum">${i<stage?ic('Check',15):i+1}</span>${t}</div>`).join('')}</div>
 <p class="muted small">${copy}</p><div class="flex wrap gap8">${btn('qwen','Перевод с ИИ','Languages','',waiting?'primary':'')}${btn('go','Задачи','ListVideo','queue')}${s.files.length?btn('pickFolder','Добавить папку','FolderOpen'):''}</div></section>`
}

function fileRow(v){
 const sel=v.id===s.current,c=clip(v.id)
 return `<div class="file ${sel?'selected':''}"><button class="filebody flex" ${act('choose',v.id)} title="${esc(v.path)}" aria-pressed="${sel}">${art(v.id,'thumb')}
 <span class="stretch stack-sm gap4"><b class="filename">${esc(v.name)}</b><span class="dim small tabnums" data-info="${v.id}">${info(c)}</span></span><span class="muted small tabnums" data-length="${v.id}">${c.dur?tm(c.dur):'—'}</span></button>
 ${ib('remove','Убрать из списка — '+v.name,'X',v.id,'xfile',16)}</div>`
}
const target=()=>s.auto?'Русский':s.lang
function voiceField(){
 if(target()!=='Русский')return hint('Info','Для этого языка доступен перевод текста. Озвучка пока только на русском.','warn')
 const choices=voices().filter(v=>['piper-dmitri-ru','piper-denis-ru'].includes(v.id))
 const v=choices.find(v=>v.id===s.local)
 if(!choices.length)return link('go','Открыть модели и выбрать голос','Boxes','models')
 return `<div class="stack-sm gap4">${pick('local',choices.map(x=>[x.id,x.name]),s.local,'Голос Piper')}${v?.ok?'':link('go','Выберите установленный голос или откройте модели','Boxes','models')}</div>`
}
function home(){
 const n=s.files.length
 return `<div class="studio"><section class="source stack" aria-label="Исходные видео">
 ${n?player(s.current)+`<div class="fileheading between wrap"><div class="flex gap8"><h2>Видео</h2><span class="badge">${n}</span><span class="dim small tabnums inline">${ic('Clock3',15)} <span id="total">${total()}</span></span></div><div class="flex gap6">${btn('pick','Добавить видео','FolderOpen','','smallbtn flat')}${ib('listMenu','Действия со списком','Ellipsis')}</div></div>
 <div class="files">${s.files.map(fileRow).join('')}</div>`:emptyFiles()}${guide()}</section>${options()}</div>`
}
function shortFolder(path){
 if(!path)return 'Выбрать папку…'
 if(path.length<=44)return path
 const parts=path.split(/[\\/]/).filter(Boolean)
 return parts[0]+'\\…\\'+parts.slice(-2).join('\\')
}
function options(){
 const n=s.files.length,aut=s.auto,CTA=state.blocked?'Обслуживание моделей…':state.running||active()?'Добавить в очередь':'Распознать речь'
 return ` <section class="panel setup stack"><div class="stack"><h2>Параметры перевода</h2>
 ${seg('mode',[['auto','Автонастройка','Sparkles'],['manual','Настроить','SlidersHorizontal']],aut?'auto':'manual','Режим перевода')}
 </div>
 <div class="langs"><div class="field"><span class="slabel">Язык видео</span><div class="langbox">${ic('ScanLine',18,'dim')}Авто</div></div>${ic('ArrowRight',18,'dim')}
 ${field('Перевести на',aut?`<div class="langbox">${ic('Globe',17,'dim')}Русский</div>`:`<div class="languageValue"><span aria-hidden="true">${esc(s.lang)}</span>${ic('ChevronDown',16,'dim')}${pick('lang',s.languages,s.lang,'Перевести на')}</div>`)}</div>
 ${field('Голос озвучки',voiceField())}
 ${aut?`<div class="autodetail"><div class="between"><span class="muted inline">${ic('AudioLines',17)}Темп речи</span><button class="inline" ${act('sync')}>Pause Sync ${ic('CircleHelp',16,'dim')}</button></div><div class="between"><span class="muted inline">${ic('Captions',17)}Субтитры</span><span>Отдельный SRT</span></div></div>`:`<div class="stack-sm manualControls">${field('Распознавание речи',pick('quality',s.models,s.quality,'Распознавание речи'))}<button class="flex jump touch" ${act('sound')}>${ic('SlidersHorizontal',18,'violet')}<span class="stretch">Звук и темп<span class="soundMore"> речи</span></span>${ic('ChevronRight',16,'dim')}</button></div>`}
 <div class="stack-sm gap4">${link('speechModels','Распознавание речи · Модели','Cpu')}<span class="small dim">${aut?'Автовыбор из установленных Whisper и TinyASR.':'Выберите установленную модель Whisper.'}</span></div>
 <div class="save stack"><div class="hr"></div>${field('Папка результата',`<button class="folder touch flex" ${act('folder')} title="${esc(s.folder||'Выбрать папку…')}">${ic('Folder',19,'violet')}<span class="stretch">${esc(shortFolder(s.folder))}</span>${ic('PencilLine',16,'dim')}</button>`)}
 <button class="btn primary big launch" ${act('launch')} ${n&&!state.blocked?'':'disabled'}>${ic('Languages',21)} ${CTA} ${ic('ArrowRight',18)}</button>
 </div></section>`
}
function levelRow(key,t,min,max,tail,step=1){
 const fmt=v=>key==='low'&&+v<2500?'Выкл.':v+tail
 return `<label class="field"><span class="between"><span>${t}</span><strong id="level-${key}" class="violet tabnums">${fmt(s[key])}</strong></span><input aria-label="${t}" data-k="${key}" type="range" min="${min}" max="${max}" step="${step}" value="${s[key]}" data-unit="${tail}" ${key==='bg'&&!s.keep?'disabled':''}></label>`
}
const mixPresets=[['custom','Пользовательский'],['translation','Только перевод'],['interview','Интервью'],['music','Музыкальные уроки'],['film','Фильмы и сериалы'],['balanced','Сбалансированный']]
const mixDucks=[['legacy','Автоматически (прежний режим)'],['on','Приглушать оригинал во время речи'],['off','Не приглушать оригинал']]
function syncMixerSound(previous){
 if(opened!=='sound')return
 for(const k of ['bg','dub']){
   const el=$(`[data-k="${k}"]`,$dlg)
   if(el&&s[k]!==previous[k]){el.value=s[k];$('#level-'+k,$dlg).textContent=s[k]+'%'}
 }
 for(const k of ['mixPreset','mixDuck']){const el=$(`[data-k="${k}"]`,$dlg);if(el){el.value=s[k];if(k==='mixDuck')el.disabled=!s.keep}}
}
function sound(){
 box('sound','Звук и темп речи',`<div class="stack gap20">${field('Баланс звука',pick('mixPreset',mixPresets,s.mixPreset,'Баланс звука'))}<div>${mark('keep','Перевод + оригинал',s.keep,'Выключено — только перевод')}</div>${levelRow('bg','Громкость оригинала',0,100,'%')}${levelRow('dub','Громкость озвучки',50,150,'%')}${field('Приглушение фона',pick('mixDuck',mixDucks,s.mixDuck,'Приглушение фона').replace('<select',s.keep?'<select':'<select disabled'))}${mark('mixPreview','Прослушать микс перед сборкой MP4',s.mixPreview,'Только одно видео в ручном режиме; пакет и авто не ждут.')}<div class="hr"></div>
 ${field('Максимальное ускорение речи',pick('speed',[['1.15','1,15× · Больше пауз'],['1.20','1,20× · Баланс'],['1.25','1,25× · Меньше пауз']],s.speed,'Максимальное ускорение речи'))}
 <div class="muted small">Pause Sync использует паузы между фразами. Если переводу не хватит времени, кадр задержится до конца реплики.</div>
 <details id="advanced"><summary>Обработка звука</summary><div class="stack sp">${levelRow('high','Убрать гул ниже',0,220,' Гц',1)}${levelRow('low','Смягчить верх',0,16000,' Гц',1)}${levelRow('lufs','Итоговая громкость',-24,-12,' LUFS')}${mark('denoise','Лёгкое шумоподавление',s.denoise)}</div></details></div>`,link('resetSound','По умолчанию','RotateCcw','','stretch')+finishBox())
}

Object.assign(actions,{
 speechModels:k=>send('speechModels',k),qwen:()=>send('qwen'),pickFolder:()=>send('pickFolder'),
 mode:v=>opt('auto',v==='auto'), pick:()=>send('pick'), folder:()=>send('folder'),
 choose:id=>{if(id!==s.current){s.current=id;render()}}, remove:v=>send('remove',v),
 launch:(_,b)=>{b.disabled=true;$('video')?.pause();if(voicePlaying)send('stop');send('launch')},
 listMenu:()=>confirmBox('Список видео','Сами файлы и задания в очереди останутся на месте.','clearFiles','','Очистить список','danger'),
 clearFiles:()=>{closeBox();send('clear')}, sound,
 resetSound:()=>{
   const def={keep:false,bg:15,dub:100,high:55,low:0,lufs:-16,denoise:false,speed:'1.15',mixPreview:false,mixDuck:'legacy',mixPreset:'custom'}
   Object.assign(s,def);for(const [k,v] of Object.entries(def))opt(k,v)
   sound()
 },
 sync:()=>box('sync','Как работает Pause Sync','<p>Программа использует свободное время после фразы. Если реплика длиннее паузы, голос слегка ускорится. При необходимости видео остановится на последнем кадре, пока диктор не договорит.</p><p class="dim small sp">Предел ускорения можно изменить в ручном режиме в разделе «Звук и темп речи».</p>',finishBox())
})
for(const k of ['lang','edge','quality','speed','policy','translationQuality','translationProfile','mixPreset','mixDuck'])changes[k]=el=>opt(k,el.value)
for(const k of ['bg','dub','high','low','lufs']){
 inps[k]=el=>$('#level-'+k).textContent=k==='low'&&+el.value<2500?'Выкл.':el.value+el.dataset.unit
 changes[k]=el=>opt(k,+el.value)
}
