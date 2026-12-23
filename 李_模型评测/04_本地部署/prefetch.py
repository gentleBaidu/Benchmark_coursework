# Pre-fetch the large final Qwen layer while the previous models are being deployed.
from download import *
if '27b-q4_K_M' not in tags: raise SystemExit('27B paused')
import msvcrt,sys
lock=(root/'prefetch.lock').open('a+b')
msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
spec=json.loads((cache/(tags[-1]+'.manifest')).read_bytes())['layers'][1]
digest=spec['digest']
assert digest.startswith('sha256:c7e0e920')
folder=cache/('pieces-'+digest[7:21])
folder.mkdir(exist_ok=True)
if (folder/'offset').exists() or (blobs/digest.replace(':','-')).exists():sys.exit()
for i in range(6):
    src=cache/f'27b-{i}.part'
    if src.exists():src.rename(folder/f'{i*8*MiB}.part')
for i in (48,64):
    src=cache/f'27bench-{i*MiB}'
    if src.exists():src.rename(folder/f'{i*MiB}.part')
def maybe(start,end):
    if (folder/'offset').exists() or (blobs/digest.replace(':','-')).exists():return
    try:
        segment(url+'blobs/'+digest,folder/(str(start)+'.part'),start,end)
    except Exception as e:log('prefetch',str(e))
with cf.ThreadPoolExecutor(max_workers=12) as pool:
    for i in range(6):pool.submit(maybe,i*8*MiB,(i+1)*8*MiB-1)
    for start in range(48*MiB,spec['size'],16*MiB):
        pool.submit(maybe,start,min(start+16*MiB,spec['size'])-1)
log('27b prefetch ended')
