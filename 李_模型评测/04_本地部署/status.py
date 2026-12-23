import json,sys,os,ctypes,msvcrt
from pathlib import Path
import download as d
import activate as a
sys.stdout.reconfigure(errors='replace')
def length(path):
    try:
        with path.open('rb') as f: return os.fstat(f.fileno()).st_size
    except OSError:return 0
def amount(path,size,digest):
    if length(path)==size: return size
    folder=d.cache/('pieces-'+digest[:14])
    total=length(path)+length(d.cache/(path.name+'.partial'))
    if folder.is_dir():
        for p in folder.iterdir():
            if p.suffix in ('.part','.inflight'):total+=length(p)
    return min(total,size)
def display(name,n,total,found=False):
    print(f'{name:30s}  {n/1e9:6.2f} / {total/1e9:5.2f} GB   {n/total:6.1%}  '+('API 已识别' if found else '待确认'))
def status():
    try:
        if not a.ours(): raise ConnectionError
        ids={x['id'].lower() for x in a.api('/v1/models')['data']} & a.names().keys()
        print('服务在线',a.base+'/v1')
    except Exception:
        ids=set()
        print('服务未启动或暂不可用')
    try:
        with (d.root/'download.lock').open('a+b') as f:
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        print('原五模型续传脚本未运行（不含 Ollama pull）')
    except OSError: print('原五模型续传脚本正在运行')
    n=amount(d.zip_path,1808745969,d.ZIP_SHA)
    display('Ollama',n,1808745969,a.stamp.is_file() and a.ours())
    unique={d.ZIP_SHA:(n,1808745969)}
    for tag in d.tags:
        m=json.loads((d.cache/(tag+'.manifest')).read_bytes())
        total=done=0
        for l in [m['config'],*m['layers']]:
            s=l['size']
            sha=l['digest'][7:]
            count=amount(d.blobs/('sha256-'+sha),s,sha)
            done+=count
            total+=s
            unique[sha]=(count,s)
        name='qwen3.5:'+tag
        display(name,done,total,name.lower() in ids)
    n=amount(d.mini_path,4965526048,d.MINI_SHA)
    unique[d.MINI_SHA]=(n,4965526048)
    display('MiniCPM4-8B Q4_K_M',n,4965526048,a.mini.lower() in ids)
    # Ollama 直接拉取的模型以安装清单为准。预分配的 partial 文件大小不代表下载量。
    for name in (a.deepseek,a.granite):
        model,tag=name.split(':')
        for version,host in (('manifests-v2','ollama.com'),('manifests','registry.ollama.ai')):
            manifest=d.storage/version/host/'library'/model/tag
            if not manifest.is_file():continue
            spec=json.loads(manifest.read_bytes())
            total=done=0
            for layer in [spec['config'],*spec['layers']]:
                size=layer['size']
                sha=layer['digest'][7:]
                count=min(size,length(d.blobs/('sha256-'+sha)))
                total+=size
                done+=count
                unique[sha]=(count,size)
            display(name,done,total,name in ids)
            break
        else:
            print(name,'API 已识别' if name in ids else '尚未登记')
    print('总下载量 %.2f / %.2f GB（含运行包，已扣除重复层）'%(sum(p[0] for p in unique.values())/1e9,sum(p[1] for p in unique.values())/1e9))
if __name__=='__main__': status()
