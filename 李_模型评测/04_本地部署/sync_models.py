import os, time, msvcrt, traceback, subprocess,sys
from download import *
os.chdir(root)
os.environ.update(TEMP=str(cache),TMP=str(cache))
lock=(root/'download.lock').open('a+b')
msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
(root/'sync.pid').write_text(str(os.getpid()))
def activate():
    script=root/'activate.py'
    if script.exists():
        r=subprocess.run([sys.executable,'-B',str(script)],creationflags=subprocess.CREATE_NO_WINDOW,timeout=600)
        log('activate exit',r.returncode)
        if r.returncode: print('Failed to activate, see logs',flush=True)
def direct(job):
    with cf.ThreadPoolExecutor(max_workers=10) as pool:
        job(pool)
def sync():
    jobs=[('Ollama',lambda p:obtain(p,zip_url,zip_path,1808745969,ZIP_SHA)),
          *[(tag,lambda p,t=tag:qwen(p,t)) for tag in tags[:3]],
          ('MiniCPM4',lambda p:obtain(p,mini_url,mini_path,4965526048,MINI_SHA)),
          *[(tag,lambda p,t=tag:qwen(p,t)) for tag in tags[3:]]]
    for n in range(3):
        failed=[]
        for name,job in jobs:
            try:
                log('stage',name)
                for attempt in range(2):
                    try:
                        direct(job)
                        break
                    except RuntimeError as err:
                        if attempt or 'retry exhausted' not in str(err): raise
                        log('retry missing parts',name)
                log('READY',name)
            except Exception:
                log(traceback.format_exc())
                failed.append((name,job))
                continue
            try: activate()
            except Exception: log(traceback.format_exc())
        if not failed: break
        jobs=failed
        time.sleep(20)
    activate()
    log('finished','incomplete: '+str([x[0] for x in failed]) if failed else 'all downloads verified')
if __name__=='__main__':sync()

