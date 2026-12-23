"""E-drive resumable downloader. Pin every payload to its published SHA-256."""
import concurrent.futures as cf, hashlib, json, os, shutil, subprocess, time, threading, winreg
from pathlib import Path
from fetch_qwen import root,storage,blobs,cache,manifests,tags,url
MiB=1024**2
ZIP_SHA='200af8fb0c11526e1f35fff6302edd18908e571da77d30a228eeed49a73b0ec1'
MINI_SHA='80b99ec4ceac302e7d474c8659e96b9f6c3bbeb73c41b2ef841c7fcb6d8250f3'
zip_path=cache/'ollama-windows-amd64.zip'
mini_path=cache/'MiniCPM4-8B-Q4_K_M.gguf'
zip_url='https://github.com/ollama/ollama/releases/download/v0.40.25/ollama-windows-amd64.zip'
mini_url='https://huggingface.co/openbmb/MiniCPM4-8B-GGUF/resolve/5e4751f57b110a0318cee65ec82109bad89c12b8/MiniCPM4-8B-Q4_K_M.gguf'
def system_proxy():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Internet Settings') as key:
            if winreg.QueryValueEx(key,'ProxyEnable')[0]:
                return winreg.QueryValueEx(key,'ProxyServer')[0]
    except OSError: pass
proxy=system_proxy()
def log(*args):
    with (root/'transfers.log').open('a',encoding='utf8') as f:
        print(time.strftime('%m-%d %H:%M:%S'),*args,file=f)
def size(p):
    return p.stat().st_size if p.exists() else 0
def hashed(p):
    with p.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()
def checked(p,n,d):
    return size(p)==n and hashed(p)==d
def segment(link,part,start,end):
    n=end-start+1
    for attempt in range(24):
        have=size(part)
        if have==n: return
        if have>n: raise RuntimeError('incorrect part size')
        tmp=part.with_suffix('.inflight')
        cmd=['curl.exe','--proto','=https','--proto-redir','=https','--connect-timeout','12',
             '--speed-limit','8192','--speed-time','55','--max-time','480','--max-filesize',str(n-have),
             '--range',f'{start+have}-{end}','-fsSL','-w','%{http_code}','-o',str(tmp)]
        if proxy and (attempt%4!=3 or 'huggingface.co/' in link): cmd.extend(['--proxy',proxy])
        p=subprocess.run(cmd+[link],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        if p.stdout.strip() in (b'206', b'200') and tmp.exists():
            if (p.stdout.strip()==b'206' or (not start and not have and size(tmp)==n)) and 0<size(tmp)<=n-have:
                with part.open('ab') as f, tmp.open('rb') as src:
                    shutil.copyfileobj(src,f,MiB)
                tmp.unlink()
                if size(part)==n: return
        if attempt in (2,6,11,18,23): log('retry',part.parent.name[:14],part.name,p.returncode,p.stdout[:4],size(part))
        time.sleep(min(1+attempt,8))
    raise RuntimeError('retry exhausted '+str(part))
def obtain(pool,link,dest,total,digest,prefix=None):
    if checked(dest,total,digest): return
    folder=cache/('pieces-'+digest[:14])
    folder.mkdir(exist_ok=True)
    prior=prefix or dest
    if size(prior)==total and checked(prior,total,digest):
        if prior!=dest: os.replace(prior,dest)
        return
    first=size(prior) if size(prior)<total else 0
    offset=folder/'offset'
    if offset.exists(): first=int(offset.read_text())
    else: offset.write_text(str(first))
    log('download',dest.name,total,first)
    batch=[]
    pos=first
    while pos<total:
        step=8*MiB if digest.startswith('c7e0e920') and pos<48*MiB else 16*MiB
        end=min(total,pos+step)-1
        chunk=folder/(str(pos)+'.part')
        if digest.startswith('c7e0e920') and pos<48*MiB:
            saved=cache/f'27b-{pos//step}.part'
            if saved.exists() and not chunk.exists(): os.replace(saved,chunk)
        batch.append((chunk,pool.submit(segment,link,chunk,pos,end)))
        pos=end+1
    cf.wait([j for _,j in batch])
    for _,j in batch: j.result()
    assembled=folder/'assembled'
    with assembled.open('wb') as out:
        if first:
            with prior.open('rb') as src:
                assert size(prior)==first
                shutil.copyfileobj(src,out,MiB)
        for part,_ in batch:
            with part.open('rb') as src: shutil.copyfileobj(src,out,MiB)
    if not checked(assembled,total,digest):
        log('integrity mismatch',dest.name)
        raise RuntimeError('integrity mismatch '+dest.name)
    os.replace(assembled,dest)
    log('verified',dest.name,total)
    for part,_ in batch: part.unlink()
    if first and prior!=dest and prior.parent==cache and prior.suffix=='.partial': prior.unlink()
def qwen(pool,t):
    src=cache/(t+'.manifest')
    data=json.loads(src.read_bytes())
    for item in sorted([data['config'],*data['layers']],key=lambda x:x['size']):
        d=item['digest']
        import re
        if not re.fullmatch('sha256:[a-f0-9]{64}',d): raise ValueError(d)
        basename=d.replace(':','-')
        obtain(pool,url+'blobs/'+d,blobs/basename,item['size'],d[7:],cache/(basename+'.partial'))
    tmp=cache/(t+'.ready')
    tmp.write_bytes(src.read_bytes())
    os.replace(tmp,manifests/t)
    log('manifest ready',t)

