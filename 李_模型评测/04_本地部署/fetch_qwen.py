"""Download only official Ollama registry manifests and their verified blobs, retaining partial files on E:."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib, json, subprocess, time, re, os, sys
root = Path(__file__).resolve().parent
storage = root/'models'
blobs = storage/'blobs'
manifests = storage/'manifests'/'registry.ollama.ai'/'library'/'qwen3.5'
cache = root/'cache'
for folder in (blobs,manifests,cache):
    folder.mkdir(exist_ok=True,parents=True)
tags = ['0.8b-q8_0','2b-q4_K_M','4b-q4_K_M','9b-q4_K_M']
url = 'https://registry.ollama.ai/v2/library/qwen3.5/'
def fetch(path, dest, partial=False):
    args=['curl.exe','--proto','=https','--proto-redir','=https','-fsSL','--connect-timeout','15','--speed-limit','8192','--speed-time','45','--max-time','5400','-o',str(dest)]
    if partial and dest.exists(): args += ['-C','-']
    for step in range(4):
        p=subprocess.run(args+[url+path],capture_output=True)
        if not p.returncode: return
        print(dest.name, 'attempt', step+1,'exit',p.returncode,p.stderr.decode(errors='replace')[:120],flush=True)
        if partial and dest.exists() and '-C' not in args: args+=['-C','-']
        time.sleep(3+step)
    raise RuntimeError('download failed: '+path)
def manifest(tag):
    dest = cache/(tag+'.manifest')
    fetch('manifests/'+tag, dest)
    m=json.loads(dest.read_bytes())
    print(tag,[(i['mediaType'].split('.')[-1],i['size']) for i in m['layers']],flush=True)
    return [m['config'],*m['layers']]
def blob(spec):
    digest=spec['digest']
    if not re.fullmatch('sha256:[a-f0-9]{64}',digest): raise ValueError(digest)
    dest=blobs/digest.replace(':','-')
    tmp=cache/(dest.name+'.partial')
    target=dest if dest.exists() else tmp
    if target==tmp and (not tmp.exists() or tmp.stat().st_size < spec['size']):
        print('downloading',dest.name[:19],spec['size'],flush=True)
        fetch('blobs/'+digest,tmp,True)
    if target.stat().st_size!=spec['size']: raise ValueError('size mismatch '+digest)
    with target.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=digest[7:]: raise ValueError('hash mismatch '+digest)
    if target==tmp: os.replace(tmp,dest)
    print('verified',dest.name[:19],spec['size'],flush=True)
if __name__=='__main__':
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs={t:pool.submit(manifest,t) for t in tags}
    with ThreadPoolExecutor(max_workers=3) as pool:
        downloads={}
        for t,j in jobs.items():
            if j.exception(): continue
            for s in sorted(j.result(), key=lambda i:i['size']):
                if s['digest'] not in downloads: downloads[s['digest']]=pool.submit(blob,s)
        errors=[]
        for t,j in jobs.items():
            try:
                for spec in j.result(): downloads[spec['digest']].result()
                tmp=cache/(t+'.ready')
                tmp.write_bytes((cache/(t+'.manifest')).read_bytes())
                os.replace(tmp,manifests/t)
                print('READY qwen3.5:'+t,flush=True)
            except Exception as e:
                errors.append(t)
                print('FAILED',t,str(e),flush=True)
    sys.exit(bool(errors))
