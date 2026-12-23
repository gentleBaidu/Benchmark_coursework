"""Start the E: installation and check model metadata without running inference."""
import ctypes, json, os, socket, subprocess, time, urllib.request, zipfile, msvcrt
import download as d
from pathlib import Path
root=d.root
runtime=root/'runtime'
exe=runtime/'ollama.exe'
stamp=runtime/'.installed'
addr='127.0.0.1:11434'
base='http://'+addr
pidfile=root/'service.pid'
mini='hf.co/openbmb/MiniCPM4-8B-GGUF:Q4_K_M'
deepseek='deepseek-r1:8b'
granite='granite3.3:8b'
targets=['qwen3.5:'+t for t in d.tags]+[mini,deepseek,granite]
client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def api(s,data=None):
    req=urllib.request.Request(base+s, data=None if data is None else json.dumps(data).encode(),headers={'Content-Type':'application/json'})
    with client.open(req,timeout=30) as r: return json.load(r)
def env():
    e=os.environ.copy()
    for k,v in dict(USERPROFILE='profile',HOME='profile',LOCALAPPDATA='profile/Local',APPDATA='profile/Roaming',TEMP='cache/tmp',TMP='cache/tmp',CUDA_CACHE_PATH='cache/cuda').items():
        (root/v).mkdir(parents=True,exist_ok=True)
        e[k]=str(root/v)
    e.update(OLLAMA_HOST=addr,OLLAMA_MODELS=str(d.storage),OLLAMA_NUM_PARALLEL='1',OLLAMA_MAX_LOADED_MODELS='1',OLLAMA_CONTEXT_LENGTH='2048',OLLAMA_NO_CLOUD='1',OLLAMA_NOPRUNE='1',OLLAMA_KEEP_ALIVE='2m',NO_PROXY='localhost,127.0.0.1',PATH=str(runtime)+os.pathsep+e['PATH'])
    return e
def install():
    if stamp.exists() and stamp.read_text().strip()==d.ZIP_SHA and exe.is_file():return True
    if d.size(d.zip_path)!=1808745969: return False
    if not d.checked(d.zip_path,1808745969,d.ZIP_SHA):raise ValueError('Invalid Ollama ZIP hash')
    with zipfile.ZipFile(d.zip_path) as z:
        for name in z.namelist():
            if not (runtime/name).resolve().is_relative_to(runtime.resolve()): raise ValueError(name)
        z.extractall(runtime)
    if not exe.is_file(): raise FileNotFoundError(exe)
    stamp.write_text(d.ZIP_SHA)
    d.log('runtime extracted')
    return True
def ours():
    if not pidfile.is_file(): return False
    k=ctypes.WinDLL('kernel32')
    k.OpenProcess.restype=ctypes.c_void_p
    h=ctypes.c_void_p(k.OpenProcess(0x1000,False,int(pidfile.read_text())))
    if not h: return False
    try:
        buf=ctypes.create_unicode_buffer(32768)
        n=ctypes.c_ulong(len(buf))
        return bool(k.QueryFullProcessImageNameW(h,0,buf,ctypes.byref(n))) and Path(buf.value).resolve()==exe.resolve()
    finally: k.CloseHandle(h)
def serve():
    if not ours():
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(('127.0.0.1',11434))==0: raise RuntimeError('11434 in use by another server')
        with (root/'service.log').open('ab') as f:
            proc=subprocess.Popen([str(exe),'serve'],env=env(),cwd=root,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
        pidfile.write_text(str(proc.pid))
    for _ in range(60):
        if not ours(): raise RuntimeError('Service exited, see service.log')
        try:
            version=api('/api/version')['version']
            if version!='0.40.25':raise ValueError(version)
            return version
        except OSError:time.sleep(1)
    raise TimeoutError('Ollama not responding')
def names():
    return {x['name'].lower():x['name'] for x in api('/api/tags')['models']}
def register():
    if mini.lower() in names() or d.size(d.mini_path)!=4965526048: return
    if not d.checked(d.mini_path,4965526048,d.MINI_SHA): raise ValueError('Invalid MiniCPM4 hash')
    (root/'Modelfile').write_text('FROM ./cache/'+d.mini_path.name+'\n',encoding='utf8')
    with (root/'mini-import.log').open('ab') as f:
        subprocess.run([str(exe),'create',mini,'-f','Modelfile'],cwd=root,env=env(),stdout=f,stderr=subprocess.STDOUT,timeout=360,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
    d.log('imported',mini)
def main():
    if not install():
        print('Waiting for Ollama ZIP')
        return
    version=serve()
    register()
    listed=names()
    ids={x['id'].lower() for x in api('/v1/models')['data']}
    report=dict(version=version,base_url=base+'/v1',checked_at=time.strftime('%Y-%m-%d %H:%M:%S'),models=[],pending=[])
    for m in targets:
        if m.lower() not in listed or m.lower() not in ids:
            report['pending'].append(m)
            continue
        name=listed[m.lower()]
        info=api('/api/show',{'model':name})
        report['models'].append(dict(name=name,details=info['details'],template=bool(info.get('template'))))
        print('OK',name)
    tmp=root/'deployed.tmp'
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    os.replace(tmp,root/'deployed.json')
    d.log('API verified',len(report['models']),f'/ {len(targets)}')
    print(base+'/v1',len(report['models']),f'/ {len(targets)} models available')
if __name__=='__main__':
    lock=(root/'activate.lock').open('a+b')
    msvcrt.locking(lock.fileno(),msvcrt.LK_LOCK,1)
    main()
