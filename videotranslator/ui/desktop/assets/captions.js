// Positions refer to the displayed picture, excluding the player's black bars.
// Text and padding share a single scale in a reference frame 1080 pixels tall.
const captionModes=[['orig','Оригинал и субтитры'],['both','Озвучка и субтитры'],['dub','Только озвучка']]
const captionFormats=[['burn','Вшить в видео'],['track','Отключаемая дорожка MP4'],['srt','Отдельный файл SRT']]
const capPresets={
 'Классический':{font:'Segoe UI',size:52,color:'#ffffff',box:true,opacity:70,stroke:2},
 'Кино':{font:'Arial',size:48,color:'#ffffff',box:false,opacity:65,stroke:3},
 'YouTube':{font:'Verdana',size:58,color:'#ffe45e',box:false,opacity:70,stroke:4},
 'Обучающее видео':{font:'Tahoma',size:46,color:'#ffffff',box:true,opacity:85,stroke:0}
}
let captionDialog=null
const capClamp=(v,min,max)=>Math.max(min,Math.min(max,v))
const capDefault=()=>({...s.subtitles,mode:s.lang==='Русский'?s.subtitles.mode:'orig'})
const capActive=()=>captionDialog?.style||capDefault()
const capScope=()=>captionDialog?$dlg:$('#main')
const capHead=style=>style.mode==='orig'?'Оригинальный звук':style.mode==='both'?'Озвучка и субтитры':'Только озвучка'
function capChoose(c,ru){
 return `<div class="cap-modes" role="group" aria-label="Что будет в видео">${captionModes.map(([v,label])=>
  `<button type="button" class="cap-choice" ${act('capMode',v)} aria-pressed="${c.mode===v}" ${!ru&&v!=='orig'?'disabled':''}><span></span>${label}</button>`).join('')}</div>`
}
function capNumber(key,label,value,min,max,step=1){
 return `<label class="field"><span class="slabel">${label}</span><input type="number" min="${min}" max="${max}" step="${step}" value="${value}" data-cap="${key}" aria-label="${label}"></label>`
}
function capStyle(c,advanced){
 if(c.mode==='dub')return ''
 const bottom=c.y>=50
 const presets=Object.entries(capPresets).find(([,v])=>Object.keys(v).every(k=>v[k]===c[k])&&c.outline==='#000000')?.[0]||''
 return `<section class="cap-format stack-sm">
 ${field('Субтитры перевода',pick('capFormat',captionFormats,c.format,'Формат субтитров'))}
 ${c.format!=='burn'?hint('Info',(c.format==='srt'?'Файл перевода сохранится рядом с MP4. ':'Субтитры можно выключить в плеере. ')+'Оформление и положение определяет плеер.'):`
 <div class="cap-pair">${capNumber('size','Размер шрифта',c.size,12,160)}
 ${field('Положение',pick('capPosition',[['bottom','Снизу'],['top','Сверху'],['custom','Вручную']],c.x===50&&[13,87].includes(c.y)?(bottom?'bottom':'top'):'custom','Положение'))}</div>
 ${advanced?`<div class="cap-pair">${capNumber('x','По ширине, %',c.x,0,100,.1)}${capNumber('y','По высоте, %',c.y,0,100,.1)}</div>`:''}
 <div class="line"><span>Тёмный фон под текстом</span><button type="button" role="switch" class="switch" aria-label="Тёмный фон под текстом" aria-checked="${c.box}" ${act('capBox')}><span></span></button></div>
 ${c.box?`<label class="field"><span class="between"><span>Прозрачность подложки</span><span class="violet tabnums" data-alpha>${100-c.opacity}%</span></span><input type="range" aria-label="Прозрачность подложки, %" title="0% — сплошной фон, 100% — полностью прозрачный" min="0" max="100" step="1" value="${100-c.opacity}" data-cap="opacity"></label>`:''}
 ${advanced?`<div class="cap-pair">
 ${field('Стиль',pick('capPreset',[['','Свой'],...Object.keys(capPresets)],presets,'Стиль'))}
 ${field('Шрифт',pick('capFont',s.captionFonts,c.font,'Шрифт'))}
 ${field('Строк в кадре',pick('capLines',[['1','Одна'],['2','До двух']],c.lines,'Строк в кадре'))}
 ${capNumber('stroke','Обводка',c.stroke,0,10)}
 ${['color','outline'].map((k,i)=>`<label class="field"><span class="slabel">${i?'Цвет обводки':'Цвет текста'}</span><input data-cap="${k}" type="color" value="${c[k]}"></label>`).join('')}
 </div>
 <div class="cap-pair">${field('Отступ от края',pick('capEdge',[['bottom','От низа'],['top','От верха']],bottom?'bottom':'top','Отсчёт отступа'))}
 ${capNumber('edge','До центра, %',+(bottom?100-c.y:c.y).toFixed(1),0,50,.1)}</div>
 <div class="dim small">Размер от 12 до 160 для кадра высотой 1080 пикселей. Масштаб подстроится под разрешение видео.</div>`:''}`}
 ${!advanced&&c.format==='burn'?btn('capOpen','Оформление и предпросмотр','SlidersHorizontal','','flat'):''}
 </section>`
}
function capPanel(c,ru,advanced=false){
 return `<div class="cap-settings stack-sm"><h3>Что будет в видео</h3>${capChoose(c,ru)}
 ${!ru?'<small class="dim">Для выбранного языка доступен перевод субтитрами с оригинальным звуком.</small>':''}
 ${capStyle(c,advanced)}</div>`
}
function capOverlay(){
 return `<div class="cap-plane" hidden><div class="cap-label" role="group" tabindex="0" aria-label="Субтитры. Стрелки перемещают, Shift и стрелки меняют размер."><span class="cap-text"></span>${['nw','ne','sw','se'].map(pt=>`<i data-grip="${pt}" aria-hidden="true"></i>`).join('')}</div></div>`
}
const capMeasure=document.createElement('canvas').getContext('2d')
function capPages(text,c,w){
 const pad=(c.box?Math.round(.18*c.size):0)+c.stroke+4
 capMeasure.font=`bold ${c.size}px "${c.font}"`
 const fits=text=>capMeasure.measureText(text).width<=w*.91-2*pad
 let wordLine='',lines=[]
 for(let word of text.trim().split(/\s+/)){
   const trial=wordLine?wordLine+' '+word:word
   if(fits(trial)){wordLine=trial;continue}
   if(wordLine)lines.push(wordLine)
   wordLine=''
   for(const letter of word){
     if(wordLine&&!fits(wordLine+letter)){lines.push(wordLine);wordLine=''}
     wordLine+=letter
   }
 }
 if(wordLine)lines.push(wordLine)
 const pages=[]
 for(let i=0;i<lines.length;i+=c.lines)pages.push(lines.slice(i,i+c.lines).join('\n'))
 return pages
}
function capCue(d,time){
 const rows=d.lines
 let i=0,j=rows.length
 while(i<j){const mid=(i+j)>>1;if(rows[mid][0]<=time)i=mid+1;else j=mid}
 const n=Math.max(0,i-1),[start,end,text]=rows[n]
 return {n,text:time>=start&&time<end?text:'',fraction:capClamp((time-start)/Math.max(end-start,1),0,.99999)}
}
function drawCaptions(fig){
 const plane=$('.cap-plane',fig)
 if(!plane||!s.subtitles)return
 const d=fig.dataset.kind==='captions'?captionDialog:null
 const style=d?.style||capDefault(),v=$('video',fig),art=$('.art',fig)
 const show=style.mode!=='dub'&&style.format==='burn'
 fig.classList.toggle('cap-edit',show)
 plane.hidden=!show
 const time=v.currentTime*1000
 const cue=d?.lines?.length?capCue(d,time):{text:'Так будет выглядеть перевод',fraction:0}
 if(d&&d.lines?.length){
   d.index=cue.n
   $('[data-cue]',$dlg).textContent=`Реплика ${cue.n+1} из ${d.lines.length}`
 }
 if(!show||!art.clientWidth||!art.clientHeight)return
 const img=$('.backdrop img',art),res=(clip(v.dataset.id).res||'').match(/(\d+)\D+(\d+)/)
 const ratio=v.videoWidth?v.videoWidth/v.videoHeight:img?.naturalWidth?img.naturalWidth/img.naturalHeight:res?+res[1]/+res[2]:16/9
 const h=Math.min(art.clientHeight,art.clientWidth/ratio),w=h*ratio,scale=h/1080
 Object.assign(plane.style,{width:w+'px',height:h+'px',left:(art.clientWidth-w)/2+'px',top:(art.clientHeight-h)/2+'px'})
 const label=$('.cap-label',plane),span=$('.cap-text',label)
 if(!cue.text){plane.hidden=true;return}
 const pages=capPages(cue.text,style,1080*ratio),total=pages.reduce((n,p)=>n+p.length,0)
 let cursor=cue.fraction*total
 const page=pages.find(p=>(cursor-=p.length)<0)||pages[0]||''
 if(span.textContent!==page)span.textContent=page
 const sz=style.size*scale,stroke=style.stroke*scale,padding=style.box?.18*sz:0
 Object.assign(label.style,{fontFamily:style.font,fontSize:sz+'px',color:style.color,
   padding:padding+'px',webkitTextStroke:(2*stroke)+'px '+style.outline,
   backgroundColor:style.box?`rgba(0,0,0,${style.opacity/100})`:'transparent'})
 const halfW=label.offsetWidth/2+stroke+4*scale,halfH=label.offsetHeight/2+stroke+4*scale
 label.style.left=capClamp(w*style.x/100,halfW,w-halfW)+'px'
 label.style.top=capClamp(h*style.y/100,halfH,h-halfH)+'px'
}
function capRedraw(){
 $$('.player:has(.cap-plane)').forEach(drawCaptions)
}
const capObserver=new ResizeObserver(items=>items.forEach(item=>{if(item.target.isConnected)drawCaptions(item.target.closest('.player'))}))
function capBind(fig){
 if(!$('.cap-plane',fig))return
 capObserver.observe($('.art',fig))
 const v=$('video',fig)
 for(const evt of ['loadedmetadata','timeupdate','seeked','error','resize'])v.addEventListener(evt,()=>drawCaptions(fig))
 fig.addEventListener('load',()=>drawCaptions(fig),true)
 drawCaptions(fig)
}
function capCommit(){
 if(!captionDialog)opt('subtitles',{...s.subtitles})
}
function capTitle(c){
 return c.mode==='dub'?'Озвучить и собрать':c.mode==='both'?'Озвучить и добавить субтитры':'Собрать видео с субтитрами'
}
function capUpdate(delta,rebuild=false,commit=true){
 const d=captionDialog,c=d?.style||s.subtitles,scope=capScope()
 Object.assign(c,delta)
 if(rebuild){
   const key=ident(document.activeElement)
   if(d){
     $('.cap-settings',scope).outerHTML=capPanel(c,d.russian,true)
     $('[data-a="capDone"]',scope).textContent=d.lines?capTitle(c):'Готово'
     $('.cap-instruction',scope).hidden=c.mode==='dub'||c.format!=='burn'
     $('.cap-audio',scope).textContent=capHead(c)
   }else $('.setup').outerHTML=options()
   if(key)$(key,scope)?.focus({preventScroll:true})
 }else{
   for(const k of ['size','x','y','edge']){
     const input=$('[data-cap="'+k+'"]',scope)
     if(input&&input!==document.activeElement)input.value=k==='edge'?Math.min(c.y,100-c.y).toFixed(1):c[k]
   }
   const pos=$('[data-k="capPosition"]',scope),edge=$('[data-k="capEdge"]',scope)
   if(pos)pos.value=c.x===50&&c.y===87?'bottom':c.x===50&&c.y===13?'top':'custom'
   if(edge)edge.value=c.y>=50?'bottom':'top'
   const alpha=$('[data-alpha]',scope)
   if(alpha)alpha.textContent=100-c.opacity+'%'
   const preset=$('[data-k="capPreset"]',scope)
   if(preset&&Object.keys(delta).some(k=>!['x','y'].includes(k)))preset.value=''
 }
 capRedraw()
 if(commit)capCommit()
}
function capShow(d){
 captionDialog=d
 const v=$('video',$('#main'))
 v?.pause()
 const nav=d.lines?`<div class="between">${ib('capPrev','Предыдущая реплика','ChevronLeft')}<span data-cue class="small muted"></span>${ib('capNext','Следующая реплика','ChevronRight')}</div>`:''
 const preview=d.media?player(d.media,'captions'):'<div class="cap-empty">Добавьте видео для просмотра на кадре</div>'
 const body=`<div class="cap-grid"><div class="cap-film stack">
 <div class="between wrap"><b>${esc(d.name||'Предпросмотр')}</b>${tag(capHead(d.style),'violet','AudioLines').replace('class="pill','class="cap-audio pill')}</div>
 ${preview}${nav}
 <div class="cap-instruction muted small" ${d.style.mode==='dub'||d.style.format!=='burn'?'hidden':''}>Перетащите текст по кадру. Потяните за угол, чтобы изменить размер текста вместе с фоном. Стрелки перемещают блок, Shift со стрелками меняет размер.</div>
 <div class="dim small">${d.lines?'В плеере звучит исходная дорожка.':'До перевода показывается пример текста.'}</div>
 </div>${capPanel(d.style,d.russian,true)}</div>`
 box('captions',d.rebuild?'Собрать заново':'Результат перевода',body,btn('capCancel','Назад')+btn('capDone',d.lines?capTitle(d.style):'Готово','Check','','primary'),'cap-modal')
 const start=d.lines?.length?(d.lines[0][0]+1)/1000:v?.currentTime||0
 attachMedia(d.media,start)
}
function capBack(){
 const previous=captionDialog?.exchange
 captionDialog=null
 if(previous){opened='exchange';showExchange(previous)}
 else closeBox()
}
Object.assign(actions,{
 capMode:mode=>capUpdate({mode},true),
 capBox:()=>capUpdate({box:!capActive().box},true),
 capOpen:()=>capShow({style:capDefault(),media:s.current,russian:s.lang==='Русский',name:s.files.find(v=>v.id===s.current)?.name}),
 capCancel:capBack,
 capDone:()=>{
   const d=captionDialog
   if(!d)return
   if(d.lines){
     capBack()
     send('exchange',['captionBuild',{id:d.id,generation:d.generation,style:d.style}])
   }else{
     captionDialog=null
     closeBox()
     capUpdate(d.style,true)
   }
 },
 capPrev:()=>capSeek(-1),capNext:()=>capSeek(1)
})
function capSeek(step){
 const d=captionDialog,v=$('video',$dlg)
 if(!d?.lines?.length||!v?.readyState)return
 const i=capClamp((d.index||0)+step,0,d.lines.length-1)
 v.pause();v.currentTime=(d.lines[i][0]+1)/1000;drawCaptions(v.closest('figure'))
}
Object.assign(changes,{
 capFormat:el=>capUpdate({format:el.value},true),
 capPosition:el=>{if(el.value!=='custom')capUpdate({x:50,y:el.value==='top'?13:87},true)},
 capPreset:el=>{if(capPresets[el.value])capUpdate({...capPresets[el.value],outline:'#000000'},true)},
 capFont:el=>capUpdate({font:el.value}),capLines:el=>capUpdate({lines:+el.value}),
 capEdge:el=>{const y=capActive().y,margin=Math.min(y,100-y);capUpdate({y:el.value==='top'?margin:100-margin})}
})
function capInput(e){
 const input=e.target,k=input.dataset.cap
 if(!k)return
 let v=input.type==='color'?input.value:input.valueAsNumber
 if(!input.validity.valid||!Number.isFinite(v)&&input.type!=='color'){
   if(e.type==='change')input.value=k==='edge'?Math.min(capActive().y,100-capActive().y).toFixed(1):capActive()[k]
   return
 }
 if(k==='opacity')v=100-v
 const delta=k==='edge'?{y:$('[data-k="capEdge"]',capScope()).value==='top'?v:100-v}:{[k]:v}
 capUpdate(delta,false,e.type==='change')
}
document.addEventListener('input',capInput)
document.addEventListener('change',capInput)
document.addEventListener('keydown',e=>{
 if(!e.target.matches('.cap-label')||!e.key.startsWith('Arrow'))return
 e.preventDefault()
 const c=capActive(),dx=+(e.key==='ArrowRight')-+(e.key==='ArrowLeft'),dy=+(e.key==='ArrowDown')-+(e.key==='ArrowUp')
 capUpdate(e.shiftKey?{size:capClamp(c.size+dx-dy,12,160)}:{x:capClamp(c.x+dx,0,100),y:capClamp(c.y+dy,0,100)})
})
document.addEventListener('pointerdown',e=>{
 const label=e.target.closest('.cap-label')
 if(!label||e.button!==0||!e.isPrimary)return
 e.preventDefault()
 const frame=label.parentElement.getBoundingClientRect(),r=label.getBoundingClientRect()
 const grip=e.target.dataset.grip,ox=r.x+r.width/2,oy=r.y+r.height/2,dx=e.clientX-ox,dy=e.clientY-oy
 const initial={...capActive()},pid=e.pointerId
 label.focus({preventScroll:true});label.setPointerCapture(pid)
 label.closest('figure').querySelector('video').pause()
 function move(ev){
   if(ev.pointerId!==pid)return
   const x=ev.clientX-dx,y=ev.clientY-dy
   const percent=(n,length,radius)=>+(100*capClamp(n,radius,length-radius)/length).toFixed(1)
   const scale=((ev.clientX-ox)*dx+(ev.clientY-oy)*dy)/Math.max(1,dx*dx+dy*dy)
   capUpdate(grip?{size:capClamp(Math.round(initial.size*scale),12,160)}:
    {x:percent(x-frame.left,frame.width,r.width/2),y:percent(y-frame.top,frame.height,r.height/2)},false,false)
 }
 function end(ev){
   if(ev.pointerId!==pid)return
   label.removeEventListener('pointermove',move)
   for(const k of ['pointerup','pointercancel','lostpointercapture'])label.removeEventListener(k,end)
   if(ev.type==='pointercancel')capUpdate(initial,false,false)
   else{
     // The final pointermove can be coalesced by WebView2 during a fast drag.
     if(ev.type==='pointerup'&&(ev.clientX!==e.clientX||ev.clientY!==e.clientY))move(ev)
     capCommit()
   }
   if(label.hasPointerCapture(pid))label.releasePointerCapture(pid)
 }
 label.addEventListener('pointermove',move)
 for(const k of ['pointerup','pointercancel','lostpointercapture'])label.addEventListener(k,end)
})
