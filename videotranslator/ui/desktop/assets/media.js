const clips=new Map(), requested=new Set(),probed=new Set()
function waveform(el,levels){
 if(!levels?.length||$('.bars',el))return
 const bars=`<span class="bars" aria-hidden="true">${levels.map(h=>`<i style="height:${h}%"></i>`).join('')}</span>`
 $('.scrub',el).insertAdjacentHTML('afterbegin',bars+'<div class="played">'+bars+'</div>')
}
const clip=id=>clips.get(id)||{}
function art(id,cls=''){
 return `<div class="art ${cls}" data-poster="${id}" aria-hidden="true">${imageFor(id)}</div>`
}
function imageFor(id){
 return clip(id).poster?`<img src="${clip(id).poster}" alt="">`:`<span class="blankIcon">${ic('Film',24)}</span>`
}
function info(c){
 return [c.res,c.size?((c.size<1048576?Math.ceil(c.size/1024)+' КБ':(c.size/1048576).toFixed(1)+' МБ')):''].filter(Boolean).join(' · ')||(c.error?'Нет данных':'Чтение…')
}
const visibleMedia=new IntersectionObserver(entries=>{
 const ids=[]
 for(const {isIntersecting,target} of entries){
   if(!isIntersecting)continue
   visibleMedia.unobserve(target)
   const id=target.dataset.poster
   if(id&&!requested.has(id)&&!clips.has(id)){requested.add(id);ids.push(id)}
 }
 for(const id of ids)send('preview',id)
},{rootMargin:'100px'})
function attachMedia(previous,position=0){
 visibleMedia.disconnect()
 $$('[data-poster]').forEach(x=>visibleMedia.observe(x))
 $$('video').forEach(v=>{
   if(v.dataset.attached)return
   v.dataset.attached='1'
   const fig=v.closest('.player'), isLine=fig.dataset.kind==='editor',b=$('[data-a="play"]',fig)
   const at=isLine?review.lines[s.phrase].at:previous===v.dataset.id?position:0
   if(!probed.has(v.dataset.id)){
     probed.add(v.dataset.id);requested.add(v.dataset.id);send('player',v.dataset.id)
   }
   waveform(fig,clip(v.dataset.id).levels)
   capBind(fig)
   function update(){
     const duration=Number.isFinite(v.duration)?v.duration:0
     const seek=$('input',fig)
     seek.max=duration||1;seek.value=v.currentTime
     seek.setAttribute('aria-valuetext',tm(v.currentTime))
     $('.scrub',fig).style.setProperty('--pct',(duration?100*v.currentTime/duration:0)+'%')
     $('.timeA',fig).textContent=tm(v.currentTime);$('.timeB',fig).textContent=tm(duration)
     b.title=v.paused?'Воспроизвести':'Приостановить'
     b.setAttribute('aria-label',b.title);b.innerHTML=ic(v.paused?'Play':'Pause',20,'fill')
   }
   v.onloadedmetadata=()=>{if(at)v.currentTime=at;update()}
   v.onplay=v.onpause=v.onseeked=update
   v.ontimeupdate=()=>{
     if(isLine&&!v.paused&&review&&v.currentTime>=review.lines[s.phrase].end)v.pause()
     update()
   }
   v.onerror=()=>{
     b.disabled=true;$('input',fig).disabled=true
     $('.mediaError',fig).hidden=false
     v.hidden=true;$('.backdrop',fig).hidden=false
   }
   v.src='https://preview.zeter.invalid/'+v.dataset.id
 })
}
function updateClip([id,c]){
 requested.delete(id);clips.set(id,c)
 if(clips.size>120){
   const old=clips.keys().next().value
   clips.delete(old);probed.delete(old)
 }
 $$(`[data-poster="${id}"]`).forEach(el=>{
   if(el.tagName==='FIGURE'){
     waveform(el,c.levels)
     $('.qmark',el).textContent=c.res||''
     $('.backdrop',el).innerHTML=imageFor(id)
     const video=$('video',el)
     if(c.poster)video.poster=c.poster
     drawCaptions(el)
   }else el.innerHTML=imageFor(id)
 })
 $$(`[data-info="${id}"]`).forEach(el=>el.textContent=info(c))
 $$(`[data-length="${id}"]`).forEach(el=>el.textContent=c.dur?tm(c.dur):'—')
 if($('#total'))$('#total').textContent=total()
}
function total(){
 return s.files.every(v=>clip(v.id).dur)?tm(s.files.reduce((n,f)=>n+clip(f.id).dur,0)):''
}
function player(id,kind='home'){
 const ed=kind==='editor',modal=kind==='movie',c=clip(id)
 return `<figure class="player ${ed?'tiny':''}" data-kind="${kind}" data-poster="${id}">
 <div class="art"><div class="backdrop" hidden>${imageFor(id)}</div><video data-id="${id}" preload="metadata" playsinline controlslist="nodownload" disablepictureinpicture ${c.poster?'poster="'+c.poster+'"':''}></video></div>
 <div class="over"><div class="stamp">${ic(ed?'Captions':'Video',15)} ${ed?'Фрагмент':modal?'Просмотр':'Исходное видео'}</div><span class="qmark">${esc(c.res||'')}</span></div>
 ${['home','captions'].includes(kind)?capOverlay():''}
 <div class="mediaError small" hidden>Встроенный плеер не смог открыть видео</div>
 ${ed?`<div class="subtitles"><span id="caption">${esc(review.lines[s.phrase].text)}</span></div>`:''}
 <figcaption class="playerfoot"><div class="flex controlset">${ib('play','Воспроизвести','Play','','mediaPlay',20)}<span class="timeA tabnums">00:00</span>
 <div class="scrub" style="--pct:0%"><input type="range" min="0" max="1" step="0.05" value="0" aria-label="Позиция в видео" data-k="seek"></div>
 <span class="timeB tabnums">${tm(c.dur||0)}</span>${ib('mute','Выключить звук','AudioLines','','',17)}
 ${ed||kind==='captions'?'':ib(modal?'close':'expand',modal?'Свернуть':'Увеличить кадр',modal?'Minimize':'Maximize',id,'',17)}</div></figcaption></figure>`
}
inps.seek=el=>{const v=$('video',el.closest('.player'));if(v.readyState)v.currentTime=+el.value}
function closeMovie(){
 const v=$('video',$dlg),prev=$('video',$('#main'))
 if(v&&prev&&prev.readyState&&v.dataset.id===prev.dataset.id)prev.currentTime=v.currentTime
}
Object.assign(actions,{
 play:(_,b)=>{
   const fig=b.closest('.player'),v=$('video',fig)
   if(v.paused){
     if(fig.dataset.kind==='editor'&&v.currentTime>=review.lines[s.phrase].end)v.currentTime=review.lines[s.phrase].at
     v.play().catch(()=>{if(v.isConnected)note('Не удалось начать просмотр.')})
   }else v.pause()
 },
 mute:(_,b)=>{
   const v=$('video',b.closest('.player'));v.muted=!v.muted;b.innerHTML=ic(v.muted?'VolumeX':'AudioLines',17)
   b.title=v.muted?'Включить звук':'Выключить звук';b.setAttribute('aria-label',b.title)
 },
 expand:(id,b)=>{
   const v=$('video');v?.pause()
   if(b.closest('.player').dataset.kind==='home'&&capDefault().mode!=='dub'&&capDefault().format==='burn')return actions.capOpen()
   box('movie','Просмотр видео',player(id,'movie'),'','wide')
   attachMedia(v?.dataset.id,v?.currentTime||0)
 }
})
