"""3000 题进阶实验页面。复用全量脚本的卡片、点阵、最新作答和 SSE 服务。"""
import time
import webbrowser
from collections import deque
import 进度服务 as full

LABELS = ("第 2 轮 · 原序重复", "第 3 轮 · 原序重复", "第 4 轮 · 选项移位")


def page():
    # 每份快照含三轮点阵。刷新、断网重连、补测时以已落盘结果重建，
    # 不用原题 ID 去重，否则同一题在第 3、4 轮会被误删。
    html = full.PAGE.split("var ES=new EventSource")[0]
    html = html.replace("五模型评测进度", "3000 题进阶评测 · 稳定性与抗干扰性")
    html = html.replace("总体进度", "追加作答总进度（第 1 轮复用全量结果）")
    html = html.replace("if(m.done!==undefined)st.done=m.done;", """
    st.done=m.done;st.ok=m.ok;st.no=m.no;st.iv=m.iv;
    el("t-"+m.id).textContent=m.total;
    el("c-"+m.id).querySelector(".sub").textContent=m.detail;
    if(st.saved!==m.grid){
      st.saved=m.grid;st.codes=Array.from(m.grid,Number);draw(m.id,st,true);
    }
    """)
    # 保留原来的实时作答行，计数和点阵统一从快照刷新。
    html = html[:html.index("  var st=state(id);if(st.seen")] + html[html.index("  var n=el(\"d-\"+id)"):]
    return html + """
var ES=new EventSource('/api/events'), last=0, ended=false;
function refresh(d){
  if(d.seq<=last)return;
  last=d.seq;snap(d);
  el('meta').textContent+='　|　'+d.message;
  if(d.finished){ended=true;ES.close();}
}
ES.onmessage=function(e){
  var d=JSON.parse(e.data);
  if(d.type==='hello')fetch('/api/progress',{cache:'no-store'}).then(r=>r.json()).then(refresh);
  if(d.type==='snapshot')refresh(d);
  if(d.type==='item')item(d);
};
ES.onerror=function(){if(!ended)el('meta').textContent='连接中断，正在重连。请查看启动窗口。'};
window.onresize=function(){S.models.forEach(m=>draw(m.id,state(m.id),true))};
</script></body></html>"""


def code(item):
    return "3" if item["is_correct"] is None else ("1" if item["is_correct"] else "2")


class Board:
    def __init__(self, folder, names, count):
        self.count=count
        self.names=names
        self.grids={m:["0"]*(3*count) for m in names}
        self.details={m:"准备中" for m in names}
        self.status={m:"等待中" for m in names}
        self.windows={m:deque() for m in names}
        self.seq=0
        self.last=0
        self.active=None
        self.message="准备固定题单"
        full.LIVE.update(folder=str(folder),started=time.time(),finished=False,
                         split_label=f"{count} 题 × 4 轮，每模型追加 {count*3} 次")
        self.push()

    def open(self,port):
        full.PAGE=page()
        url=full.start_progress_server(port,None)
        if not url:raise RuntimeError("进度端口被占用，请用 --web-port 指定其他端口")
        print("进度页面",url,flush=True)
        webbrowser.open(url)
        return url

    def push(self,message=None,finished=False):
        now=time.time()
        if message is not None:self.message=message
        data=[]
        for m,name in self.names.items():
            grid="".join(self.grids[m])
            total=len(grid)
            done=total-grid.count("0")
            rate=eta=None
            w=self.windows[m]
            if self.status[m]=="进行中" and len(w)>1 and w[-1]-w[0]>0:
                rate=(len(w)-1)/(w[-1]-w[0])
                eta=(total-done)/rate
            data.append(dict(id=m,name=name,run_id=m,total=total,done=done,grid=grid,
                             ok=grid.count("1"),no=grid.count("2"),iv=grid.count("3"),
                             status=self.status[m],detail=self.details[m],rate=rate,eta=eta))
        self.last=now
        self.seq+=1
        done=sum(r["done"] for r in data)
        total=sum(r["total"] for r in data)
        speed=next((r["rate"] for r in data if r["rate"]),None)
        full.LIVE.update(type="snapshot",seq=self.seq,models=data,overall_done=done,
                         overall_total=total,message=self.message,elapsed=now-full.LIVE["started"],
                         eta_total=(total-done)/speed if speed else None,finished=finished)
        full.broadcast(dict(full.LIVE))

    def record(self,i,n,q,ans):
        m=self.active
        self.grids[m][(i-1)*self.count+n-1]=code(ans)
        self.details[m]=f"{LABELS[i-1]}  {n}/{self.count}"
        now=time.time()
        w=self.windows[m]
        if w and now-w[-1]>60:w.clear()
        w.append(now)
        while len(w)>2 and now-w[0]>60:w.popleft()
        full.broadcast(dict(type="item",run=m,id=f"{i}:{q.id}",c=int(code(ans)),
                            q=f"第{i+1}轮 · {q.subject}",s=" ".join(q.stem.split())[:90],
                            p=ans["pred"] or "无效",g=q.answer))
        if now-self.last>=0.8 or n==self.count:self.push()
