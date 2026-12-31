// Worker for the pinned single-thread TinyASR ABI. No browser, WASI or network imports.
'use strict'
const fs = require('node:fs'), path = require('node:path')
const { createHash } = require('node:crypto')
const { gunzipSync } = require('node:zlib')
const [dir, wav, start, count, pins] = process.argv.slice(2)
const hashes = JSON.parse(pins)
function asset(name) {
  const file = path.join(dir,name)
  const [size, hash] = hashes[name]
  if (fs.statSync(file).size !== size) throw Error('size')
  const bytes = fs.readFileSync(file)
  if (createHash('sha256').update(bytes).digest('hex') !== hash) throw Error('checksum')
  return name.endsWith('.gz') ? gunzipSync(bytes, {maxOutputLength:128*1024*1024}) : bytes
}
const mod = new WebAssembly.Module(asset('tinyasr.wasm'))
const x = new WebAssembly.Instance(mod, {env:{now:()=>performance.now()}}).exports
const heap = () => new Uint8Array(x.memory.buffer)
function put(bytes) {
  const p=x.tinyasr_alloc(bytes.length)
  heap().set(bytes,p)
  return [p,bytes.length]
}
function str(p) {
  const buf=heap(), end=buf.indexOf(0,p)
  if (!p || end<0 || end-p>1048576) throw Error('text')
  return new TextDecoder('utf-8',{fatal:true}).decode(buf.subarray(p,end))
}
const fd=fs.openSync(wav,'r')
function pcm(offset,n) {
  const b=Buffer.alloc(n*2)
  if (fs.readSync(fd,b,0,b.length,+start+offset*2)!==b.length) throw Error('short audio')
  const p=x.tinyasr_alloc(n*4), dst=new Float32Array(x.memory.buffer,p,n)
  for(let i=0;i<n;i++) dst[i]=b.readInt16LE(i*2)/32768
  return p
}
function detect(){
  const lid=put(asset('tinylid.bin.gz')), h=x.tinylid_load(...lid)
  if(!h) throw Error('lid')
  const n=x.tinylid_num_languages(h), size=Math.min(+count,480000)
  const out=x.tinyasr_alloc(n*4), last=Math.max(0,+count-size)
  // Scan beginning, then offsets up to 10 minutes and the entire remaining
  // timeline. Confidence consensus is a heuristic, not a speech/VAD guarantee.
  const candidates=[...new Set([0,...Array.from({length:10},(_,i)=>Math.min(last,(i+1)*960000)),
    ...Array.from({length:16},(_,i)=>Math.floor(last*i/15))])].sort((a,b)=>a-b)
  const offsets=[]
  for(const offset of candidates){
    if(!offsets.length || offset-offsets[offsets.length-1]>=size/2) offsets.push(offset)
  }
  if(last && offsets[offsets.length-1]!==last && last-offsets[offsets.length-1]>=size/4) offsets.push(last)
  const samples=[], votes=new Map()
  try {
    for(const offset of offsets){
      const p=pcm(offset,size)
      try {
        const input=new Float32Array(x.memory.buffer,p,size)
        let energy=0
        for(let i=0;i<size;i+=16) energy+=input[i]*input[i]
        const rms=Math.sqrt(energy/Math.ceil(size/16))
        if(rms<0.0005){ samples.push({offset_sec:offset/16000,silent:true}); continue }
        if(x.tinylid_predict(h,p,size,16000,0,out)!==0) throw Error('language')
        const probs=new Float32Array(x.memory.buffer,out,n).slice()
        const prob=Math.max(...probs)
        if(!Number.isFinite(prob)) continue
        const lang=str(x.tinylid_language(h,probs.indexOf(prob)))
        samples.push({offset_sec:offset/16000,lang,prob})
        if(prob>=0.50){
          const vote=votes.get(lang)||{lang,count:0,weight:0}
          vote.count++; vote.weight+=prob; votes.set(lang,vote)
        }
      } finally { x.tinyasr_dealloc(p,size*4) }
    }
    const ranked=[...votes.values()].sort((a,b)=>b.weight-a.weight)
    const best=ranked[0], runner=ranked[1]
    const agreed=best && (!runner || best.weight>=runner.weight*1.25)
    const result={lang:agreed?best.lang:'unknown',prob:agreed?best.weight/best.count:0,samples}
    fs.writeSync(2,'TINYASR_LANGUAGE '+JSON.stringify(result)+'\n')
    return result
  } finally {
    x.tinyasr_dealloc(out,n*4); x.tinylid_free(h); x.tinyasr_dealloc(...lid)
  }
}
const result=detect()
result.groups=[]
if (['en','ru','uk'].includes(result.lang) && result.prob>=0.50) {
  const pack=put(asset('en-ru-uk.tzf.gz')), vad=put(asset('silero_vad.onnx.gz'))
  const err=x.tinyasr_alloc(512), model=x.tinyasr_load(...pack,...vad,err,512)
  if(!model) throw Error('model: '+str(err))
  const [lang]=put(Buffer.from(result.lang+'\0'))
  const f=x.tinyasr_file_new(model,lang,4,err,512)
  if(!f) throw Error('file: '+str(err))
  let total=0
  function drain(){
    for(let r;(r=x.tinyasr_file_next(f));){
      const text=str(r)
      total+=text.length
      if(total>4000000 || result.groups.length>=10000) throw Error('limit')
      result.groups.push(JSON.parse(text))
    }
  }
  let lastProgress=-Infinity
  for(let i=0;i<+count;i+=160000) {
    const size=Math.min(160000,+count-i), p=pcm(i,size)
    x.tinyasr_file_push(f,p,size)
    x.tinyasr_dealloc(p,size*4)
    drain()
    // Actual audio submitted and drained; never mix telemetry into result JSON.
    const done=i+size, now=performance.now()
    if(now-lastProgress>=1000 || done===+count) {
      fs.writeSync(2,'TINYASR_PROGRESS '+done+' '+count+'\n')
      lastProgress=now
    }
  }
  x.tinyasr_file_finish(f)
  drain()
  x.tinyasr_file_free(f)
}
fs.closeSync(fd)
process.stdout.write(JSON.stringify(result))
