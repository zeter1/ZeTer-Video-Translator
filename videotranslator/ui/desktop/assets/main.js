let s={jobs:[],files:[],current:'',jobFilter:'all',library:'voices',voiceTab:'all',sample:'Добрый день. Это проверка русского голоса.',sampleSpeed:'1.00',term:'',logTask:'all',level:'all',events:[],only:false,find:'',phrase:0,editError:''},opened='',opener='',snackTimeout,seq=0,view='home'
const send=(command,obj=null)=>window.chrome.webview.postMessage([channel,++seq,command,obj])
window.addEventListener('error',e=>send('uiError',{kind:e.error?.name||'Unknown',line:e.lineno||0,column:e.colno||0}))
let state={},catalog={items:[]},review=null,voicePlaying='',notices=[],unread=false
function nav(k){const [label,i]=navData[k],sel=k===view;return `<button ${act('go',k)} class="navitem ${sel?'active':''}" ${sel?'aria-current="page"':''} title="${label}">${ic(i,20)}<span>${label}</span></button>`}
function shell(){
 $('#shell').innerHTML=`<aside><div class="brand" title="ZeTer Video Translator">${brand()}<div><span class="product">ZeTer</span><span class="subbrand">Video Translator</span></div></div><nav aria-label="Основные разделы"><div class="navgroup">${['home','queue'].map(nav).join('')}</div><div class="navgroup">${['voices','models','logs'].map(nav).join('')}</div></nav><div class="navbottom stack"><div id="rail"></div><nav class="navgroup">${nav('settings')}${nav('about')}</nav></div></aside>
 <div class="workspace"><header class="topbar"><div class="flex">${ib('menu','Открыть меню','Menu','','mobile',23)}<div><span class="compact-brand">ZeTer Video Translator</span><h1 tabindex="-1">${view==='editor'?'Редактор перевода':navData[view][2]}</h1></div></div><div class="toptools">${ib('toggle',s.light?'Тёмная тема':'Светлая тема',s.light?'Moon':'Sun','light','theme',19)}${ib('bell','Уведомления','Bell')}</div></header>
 <main id="main"></main></div>`
}

const job=id=>s.jobs.find(t=>t.id===id), active=()=>s.jobs.find(t=>['run','review'].includes(t.state))
const opt=(k,v)=>send('option',[k,v])
function updateNav(){
 const n=s.jobs.filter(t=>['run','review','wait','resume','edgewait'].includes(t.state)).length
 const queueButton=$('aside .navitem[data-v="queue"]')
 $('.badge',queueButton)?.remove()
 if(n)queueButton.insertAdjacentHTML('beforeend',`<b class="badge">${n}</b>`)
 const t=active()
 $('#rail').innerHTML=t&&view!=='queue'?railJob(t):''
 $('.toptools [data-a="bell"]').innerHTML=ic('Bell',19)+(unread?'<span class="unread"></span>':'')
}
function theme(){
 document.documentElement.classList.toggle('light',s.light)
 const b=$('.theme'),name=s.light?'Тёмная тема':'Светлая тема'
 b.innerHTML=ic(s.light?'Moon':'Sun');b.title=name;b.setAttribute('aria-label',name)
}
function render(top=false){
 const key=ident(document.activeElement)
 const page={home,queue,editor,voices:voicePage,models:modelPage,logs:journal,settings,about}[view]
 if(top||!$('#main'))shell()
 theme()
 updateNav()
 const main=$('#main')
 const prev=$('.files')?.scrollTop||$('.fraglist')?.scrollTop||0
 const media=$('video',main),pos=media?.currentTime||0
 main.innerHTML=page()
 const list=$('.files')||$('.fraglist')
 if(list&&!top)list.scrollTop=prev
 attachMedia(media?.dataset.id,pos)
 if(view==='editor'&&review)scrollLine()
 if(view==='voices'&&s.library==='dict')send('say',s.sample)
 if(!$dlg.open){
   if(top){window.scrollTo(0,0);$('h1').focus({preventScroll:true})}
   else if(key)$(key,$('#shell'))?.focus({preventScroll:true})
 }
}
function go(k){
 if(k==='editor' ? !review : !Object.hasOwn(navData,k))return
 closeBox(false)
 if(voicePlaying)send('stop')
 view=k;render(true)
}
function showState(p){
 Object.assign(s,p.form,{files:p.files,events:p.logs,jobs:p.tasks.map(makeJob)})
 s.current=s.files[0]?.id||''
 state=p.status;catalog=p.catalog;notices=p.notices;unread=!!notices.length
 render(true);document.body.classList.add('ready');send('paint')
}
function settingsChanged(form){
 Object.assign(s,form)
 theme()
 if(view==='home'){
   const key=ident(document.activeElement)
   $('.setup').outerHTML=options()
   capRedraw()
   if(key&&!opened)$(key,$('#shell'))?.focus({preventScroll:true})
 }else if(view==='settings'||view==='models'||view==='voices'&&s.library!=='dict')render()
 if(dictionary===s.pron)pronError=''
 if($('#words')){
   $('#wordError').textContent=pronError
   send('say',s.sample)
 }
 $$('[role=switch][data-a="toggle"]').forEach(b=>b.setAttribute('aria-checked',String(s[b.dataset.v])))
}
function refreshStatus(p){
 if(p.saveError&&!state.saveError)note('Настройки не сохранены. Проверьте права на запись.')
 const before=state;state=p
 if(view==='home'&&(p.blocked!==before.blocked||p.running!==before.running))$('.setup').outerHTML=options()
 if(view==='models')render()
 if(view==='queue'&&(p.cancel!==before.cancel||p.message!==before.message))render()
 if(view==='about'&&(p.releaseStatus!==before.releaseStatus||p.checkingRelease!==before.checkingRelease))render()
 if(view==='settings'&&p.saveError!==before.saveError)render()
}
Object.assign(actions,{
 go,close:()=>closeBox(),menu:()=>box('nav','Разделы',`<div class="stack-sm">${Object.keys(navData).map(nav).join('')}</div>`),
 toggle:v=>opt(v,!s[v]),link:v=>send('link',v),
})
