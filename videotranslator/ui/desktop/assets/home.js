function emptyFiles(){return `<div class="drop">${empty('Clapperboard','Выберите видео для перевода','Добавьте один ролик или сразу всю папку.',`<div class="flex wrap gap8">${btn('pick','Выбрать видео','FolderOpen','','primary')}${btn('pickFolder','Добавить папку','FolderOpen')}</div>`)}<small class="dim">MP4, MOV, MKV, AVI, WebM, TS, FLV</small></div>`}

function fileRow(v){
 const sel=v.id===s.current,c=clip(v.id)
 return `<div class="file ${sel?'selected':''}"><button class="filebody flex" ${act('choose',v.id)} title="${esc(v.path)}" aria-pressed="${sel}">${art(v.id,'thumb')}
 <span class="stretch stack-sm gap4"><b class="filename">${esc(v.name)}</b><span class="dim small tabnums" data-info="${v.id}">${info(c)}</span></span><span class="muted small tabnums" data-length="${v.id}">${c.dur?tm(c.dur):'—'}</span></button>
 ${ib('remove','Убрать из списка — '+v.name,'X',v.id,'xfile',16)}</div>`
}
const target=()=>s.lang
function voiceField(){
 if(target()!=='Русский')return hint('Info','Для этого языка доступен перевод текста. Озвучка пока только на русском.','warn')
 const list=voices().filter(v=>v.ok)
 const selected=list.find(v=>s.policy==='edge'?v.engine==='edge'&&v.key===s.edge:v.id===s.local)
 const choices=list.map(v=>[v.id,v.engine==='edge'?'Edge · '+v.name+' · онлайн':v.name])
 if(!selected)choices.unshift(['','Выберите голос'])
 return `<div class="stack-sm gap4">${pick('local',choices,selected?.id||'','Голос озвучки')}${selected?.engine==='edge'?'<small class="dim">Перед отправкой перевода в Microsoft программа запросит разрешение.</small>':selected?'':link('go','Установить локальный голос','Boxes','models')}</div>`
}
function home(){
 const n=s.files.length
 return `<div class="studio"><section class="source stack" aria-label="Исходные видео">
 ${n?player(s.current)+`<div class="cap-short between wrap"><span class="small muted">Пример субтитров · перетащите текст или потяните за угол</span>${btn('capOpen','Оформление','SlidersHorizontal','','smallbtn')}</div><div class="fileheading between wrap"><div class="flex gap8"><h2>Видео</h2><span class="badge">${n}</span><span class="dim small tabnums inline">${ic('Clock3',15)} <span id="total">${total()}</span></span></div><div class="flex gap6">${btn('pick','Добавить видео','FolderOpen','','smallbtn flat')}${ib('listMenu','Действия со списком','Ellipsis')}</div></div>
 <div class="files">${s.files.map(fileRow).join('')}</div><div class="flex wrap gap8">${btn('pickFolder','Добавить папку','FolderOpen')}</div>`:emptyFiles()}</section>${options()}</div>`
}
function shortFolder(path){
 if(!path)return 'Выбрать папку…'
 if(path.length<=44)return path
 const parts=path.split(/[\\/]/).filter(Boolean)
 return parts[0]+'\\…\\'+parts.slice(-2).join('\\')
}
function options(){
 const c=capDefault()
 const n=s.files.length,CTA=state.blocked?'Обслуживание моделей…':state.running||active()?'Добавить в очередь':'Распознать речь'
 return `<section class="panel setup stack">
 <h2>Параметры перевода</h2>
 <div class="field"><span class="slabel">Язык видео</span><div class="langbox">${ic('ScanLine',18,'dim')}Автоопределение языка</div></div>
 ${field('Перевести на',pick('lang',s.languages,s.lang,'Перевести на'))}
 ${capPanel(c,s.lang==='Русский')}
 ${c.mode==='orig'?'':field('Голос озвучки',voiceField())}
 ${field('Распознавание речи',pick('quality',s.models,s.quality,'Распознавание речи'))}
 <div class="stack-sm gap4">${link('speechModels','Распознавание речи · Модели','Cpu')}<span class="small dim">Автовыбор учитывает память, видеокарту и установленные модели. TinyASR: английский, русский, украинский; для остальных языков нужен Whisper.</span></div>
 ${field('Папка результата',`<button class="folder touch flex" ${act('folder')} title="${esc(s.folder||'Выбрать папку…')}">${ic('Folder',19,'violet')}<span class="stretch">${esc(s.folder||'Выбрать папку…')}</span>${ic('PencilLine',16,'dim')}</button>`)}
 ${c.mode==='orig'?hint('AudioLines','Сохранятся исходные голоса, музыка и темп видео.'):'<div class="hr"></div><h3>Звук и темп речи</h3>'+soundFields()}
 <div class="hr"></div>
 <button class="btn primary big launch" ${act('launch')} ${n&&!state.blocked?'':'disabled'}>${ic('Languages',21)} ${CTA} ${ic('ArrowRight',18)}</button>

 </section>`
}
function levelRow(key,t,min,max,tail,step=1){
 const fmt=v=>key==='low'&&+v<2500?'Выкл.':v+tail
 return `<label class="field"><span class="between"><span>${t}</span><strong id="level-${key}" class="violet tabnums">${fmt(s[key])}</strong></span><input aria-label="${t}" data-k="${key}" type="range" min="${min}" max="${max}" step="${step}" value="${s[key]}" data-unit="${tail}" ${key==='bg'&&!s.keep?'disabled':''}></label>`
}
function soundFields(){
 return `<div class="stack audioFields">

 ${mark('keep','Перевод + оригинал',s.keep,'Выключено — только перевод')}
 ${levelRow('bg','Громкость оригинала',0,100,'%')}
 ${levelRow('dub','Громкость озвучки',50,150,'%')}

 ${mark('mixPreview','Прослушать микс перед сборкой MP4',s.mixPreview,'Для одного видео; пакетная обработка не ждёт.')}
 ${field('Максимальное ускорение речи',pick('speed',[['1.15','1,15× · Больше пауз'],['1.20','1,20× · Баланс'],['1.25','1,25× · Меньше пауз']],s.speed,'Максимальное ускорение речи'))}
 <p class="muted small">Pause Sync использует паузы между фразами. Если переводу не хватит времени, кадр задержится до конца реплики.</p>
 <div class="hr"></div><h3>Обработка звука</h3>
 ${levelRow('high','Убрать гул ниже',0,220,' Гц',1)}
 ${levelRow('low','Смягчить верх',0,16000,' Гц',1)}
 ${levelRow('lufs','Итоговая громкость',-24,-12,' LUFS')}
 ${mark('denoise','Лёгкое шумоподавление',s.denoise)}
 ${link('resetSound','По умолчанию','RotateCcw','','stretch')}
 </div>`
}
Object.assign(actions,{
 speechModels:k=>send('speechModels',k),qwen:()=>send('qwen'),pickFolder:()=>send('pickFolder'),
 pick:()=>send('pick'), folder:()=>send('folder'),
 choose:id=>{if(id!==s.current){s.current=id;render()}}, remove:v=>send('remove',v),
 launch:(_,b)=>{
   if(capDefault().mode!=='orig'&&target()==='Русский'&&!$('.setup [data-k="local"]')?.value)return note('Выберите голос озвучки или установите его в разделе «Модели».')
   b.disabled=true;$('video')?.pause();if(voicePlaying)send('stop');send('launch')},
 listMenu:()=>confirmBox('Список видео','Сами файлы и задания в очереди останутся на месте.','clearFiles','','Очистить список','danger'),
 clearFiles:()=>{closeBox();send('clear')},
 resetSound:()=>{
   const def={keep:false,bg:15,dub:100,high:55,low:0,lufs:-16,denoise:false,speed:'1.15',mixPreview:false,mixDuck:'legacy',mixPreset:'custom'}
   Object.assign(s,def);for(const [k,v] of Object.entries(def))opt(k,v)
 },
 sync:()=>box('sync','Как работает Pause Sync','<p>Программа использует свободное время после фразы. Если реплика длиннее паузы, голос слегка ускорится. При необходимости видео остановится на последнем кадре, пока диктор не договорит.</p><p class="dim small sp">Предел ускорения можно изменить в параметрах перевода.</p>',finishBox())
})
for(const k of ['lang','edge','quality','speed','policy','translationQuality','translationProfile','mixPreset','mixDuck'])changes[k]=el=>opt(k,el.value)
for(const k of ['bg','dub','high','low','lufs']){
 inps[k]=el=>$('#level-'+k).textContent=k==='low'&&+el.value<2500?'Выкл.':el.value+el.dataset.unit
 changes[k]=el=>opt(k,+el.value)
}
