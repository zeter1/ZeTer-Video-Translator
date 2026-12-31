// Render actual home template with a synthetic state, without user files.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict')
const ctx=vm.createContext({console,actions:{},changes:{},inps:{}})
vm.runInContext(fs.readFileSync('videotranslator/ui/desktop/assets/ui.js','utf8')
 .replace("const $dlg=$('#modal'), actions={}, inps={}, changes={}", "const $dlg=null, actions={}, inps={}, changes={}"),ctx)
vm.runInContext(`
const s={files:[],jobs:[],auto:true,lang:'Русский',languages:['Русский','English'],local:'piper-dmitri-ru',
 models:['small','base','TinyASR — EN / RU / UK (CPU)','Автовыбор модели — по ресурсам компьютера'],quality:'small',folder:'output',mixPreset:'custom',mixDuck:'legacy',
 keep:true,bg:15,dub:100,high:55,low:0,lufs:-16,denoise:false,speed:'1.15',mixPreview:false};
const state={},active=()=>null,voices=()=>[
 {id:'piper-dmitri-ru',engine:'piper',name:'Дмитрий',ok:true},
 {id:'silero-baya-ru',engine:'piper',name:'Бая',ok:true},
 {id:'piper-irina-ru',engine:'piper',name:'Ирина',ok:false},
 {id:'edge0',engine:'edge',name:'Edge',ok:true}];
`,ctx)
vm.runInContext(`
const document={createElement:()=>({getContext:()=>({})}),addEventListener:()=>{}}
class ResizeObserver{}
s.subtitles={mode:'dub',format:'burn',size:52,x:50,y:87,box:true,opacity:58,lines:2,stroke:2}
`,ctx)
vm.runInContext(fs.readFileSync('videotranslator/ui/desktop/assets/captions.js','utf8'),ctx)
vm.runInContext(fs.readFileSync('videotranslator/ui/desktop/assets/home.js','utf8'),ctx)
const page=vm.runInContext('home()',ctx)
assert(page.includes('silero-baya-ru')&&!page.includes('piper-irina-ru')&&page.includes('edge0'))
assert(!page.includes('class="steps"'))
assert(!page.includes('Автонастройка'))
assert(!page.includes('<details'))
assert(!page.includes('data-a="sound"'))
assert(page.indexOf('Исходные видео')<page.indexOf('Параметры перевода'))
assert(page.includes('data-k="lang"'))
const sub=vm.runInContext("s.subtitles.mode='orig';options()",ctx)
assert(sub.includes('Прозрачность подложки')&&sub.includes('data-alpha>42%'))
assert(sub.includes('data-cap="size"')&&sub.includes('data-a="capOpen"'))
assert(!sub.includes('data-k="local"'))
assert(vm.runInContext("s.subtitles.mode='both';options()",ctx).includes('data-k="local"'))
vm.runInContext("s.subtitles.mode='dub'",ctx)
assert(!page.includes('data-k="mixPreset"'))
assert(!page.includes('Баланс звука'))
assert(!page.includes('data-k="mixDuck"'))
assert(!page.includes('Приглушение фона'))
assert(!page.includes('data-a="qwen"'))
assert(!page.includes('data-v="queue"'))
for(const key of ['quality','local','bg','dub','speed','high','low','lufs'])assert(page.includes('data-k="'+key+'"'),key)
for(const key of ['keep','mixPreview','denoise','launch','resetSound'])assert(page.includes('data-v="'+key+'"')||page.includes('data-a="'+key+'"'),key)
assert(page.includes('Обработка звука'))
assert(page.includes('Звук и темп речи'))
console.log('PASS home layout')

assert(page.includes('TinyASR — EN / RU / UK (CPU)'))
assert(page.includes('Автовыбор модели — по ресурсам компьютера'))
assert(page.indexOf('data-k="quality"')<page.indexOf('data-a="launch"'))
assert(!page.includes('homeExchange'))
if(process.argv[2]){
 const dir='videotranslator/ui/desktop/assets/'
 const css=['base','views','compact','desktop'].map(x=>fs.readFileSync(dir+x+'.css','utf8')).join('\n')
 const icons=fs.readFileSync(dir+'icons.svg','utf8')
 const script=`const a=document.querySelector('.source').getBoundingClientRect(),b=document.querySelector('.setup').getBoundingClientRect();
 const launch=document.querySelector('.launch').getBoundingClientRect();
 const ok=b.top>=a.bottom&&Math.abs(a.left-b.left)<2&&Math.abs(a.width-b.width)<2&&launch.top>b.top&&launch.bottom<=b.bottom&&document.documentElement.scrollWidth<=innerWidth+1;
 document.body.dataset.layout=ok?'PASS':'FAIL';`
 fs.writeFileSync(process.argv[2], '<!doctype html><html lang="ru" class="light"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'"><style>'+css+'</style><body class="ready">'+icons+'<div id="shell"><aside></aside><div class="workspace"><header class="topbar"><h1>Новый перевод</h1></header><main>'+page+'</main></div></div><script>'+script+'</script></body></html>','utf8')
}
