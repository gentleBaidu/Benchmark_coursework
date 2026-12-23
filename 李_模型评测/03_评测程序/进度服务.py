import argparse
import configparser
import csv
import json
import os
import queue
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG=ROOT
BACKEND=ROOT/"backend"
OLLAMA = "http://127.0.0.1:11434"
FINAL = {"succeeded", "failed", "cancelled"}


class Stop(Exception):
    """可以直接显示给用户的错误。"""


# ---------- 进度页面 ----------
LIVE = {"models": [], "overall_done": 0, "overall_total": 0, "eta_total": None, "resume": None}
MODEL_NAMES = {}
ID_SPLIT = {}          # 题号 -> 分区；跑全部题目时用它把成绩按训练/开发/测试分开统计
SPLIT_LABEL = {"all": "全部 21,000 题（训练 + 开发 + 测试）", "test": "测试集 9,996 题",
               "dev": "开发集 1,000 题", "train": "训练集 10,000 题"}

PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>五模型评测进度</title>
<style>
body{font-family:"Microsoft YaHei",sans-serif;margin:20px auto;max-width:900px;padding:0 16px;background:#f5f6f8;color:#222}
h1{font-size:20px;margin:0 0 6px}.meta{color:#666;font-size:13px;margin-bottom:14px;line-height:1.7}
h2{font-size:15px;margin:18px 0 8px;color:#444}
.card{background:#fff;border-radius:8px;padding:14px 18px;margin-bottom:12px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:12px}
.name{font-weight:bold;font-size:15px}.sub{color:#888;font-size:12px;margin-left:6px}
.st{font-size:13px;padding:2px 10px;border-radius:10px;background:#eceef1;white-space:nowrap}
.st-done{background:#dff5e5;color:#1c7a3d}.st-run{background:#dce9ff;color:#1f55b8}.st-bad{background:#fde2e2;color:#a52020}
.big{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-top:6px}
.n{font-size:34px;font-weight:bold;color:#1f55b8;line-height:1;font-variant-numeric:tabular-nums}
.n.hit{animation:hit .25s}
@keyframes hit{0%{transform:scale(1.18);color:#e07a1f}100%{transform:scale(1)}}
.of{color:#888;font-size:14px}.pc{font-size:18px;font-weight:bold;color:#333;margin-left:4px}
.k{font-size:13px;color:#555;margin-left:14px}.k b{font-size:15px;color:#222}
.bar{height:12px;background:#e6e8ec;border-radius:6px;margin:10px 0 8px;overflow:hidden}
.bar i{display:block;height:100%;background:#2f6fed;width:0;transition:width .3s}
canvas{display:block;width:100%;image-rendering:pixelated;margin:2px 0 6px}
.num{font-size:13px;color:#444;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
.legend{font-size:12px;color:#777;display:flex;gap:14px;margin:6px 0 0}.legend i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px;vertical-align:-1px}
#feed{max-height:330px;overflow:auto}
.f{display:flex;align-items:center;gap:10px;padding:7px 10px;border-bottom:1px solid #f0f1f3;font-size:13px;animation:in .3s}
@keyframes in{from{background:#fff3d6;transform:translateY(-6px);opacity:0}to{background:#fff;transform:none;opacity:1}}
.fb{width:22px;height:22px;border-radius:50%;color:#fff;font-weight:bold;text-align:center;line-height:22px;flex:none;font-size:13px}
.c1{background:#2fa35a}.c2{background:#e04b4b}.c3{background:#d9a520}
.fm{font-weight:bold;flex:none}.ft{color:#888;flex:none}.fs{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fa{color:#555;flex:none;max-width:330px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.fa b{color:#111}
</style></head><body>
<h1>五模型评测进度</h1><div class="meta" id="meta">正在读取进度…</div>
<div class="card"><div class="top"><span class="name">总体进度</span></div>
<div class="big"><span class="n" id="totn" style="font-size:26px">0</span><span class="of" id="toto">/ 道题</span></div>
<div class="bar"><i id="totbar"></i></div><div class="num"><span id="toteta"></span><span id="totpc"></span></div></div>
<h2>最新作答（每答完一题实时出现）</h2>
<div class="card"><div id="feed"><div class="num">等待第一道题…</div></div></div>
<h2>各模型进度</h2>
<div class="legend"><span><i style="background:#2fa35a"></i>答对</span><span><i style="background:#e04b4b"></i>答错</span><span><i style="background:#d9a520"></i>无效作答（格式不对或请求失败）</span><span><i style="background:#e9ebef"></i>还没答</span></div>
<div id="list"></div>
<script>
var S={models:[],byRun:{},st:{},feeds:0};
var COLORS={0:"#e9ebef",1:"#2fa35a",2:"#e04b4b",3:"#d9a520"};
function el(id){return document.getElementById(id)}
function fmt(s){if(s==null)return "";s=Math.round(s/60);return s>=60?Math.floor(s/60)+" 小时 "+(s%60)+" 分":s+" 分钟"}
function pct(d,t){return t?(100*d/t).toFixed(1)+"%":"0%"}
function esc(x){return String(x==null?"":x).replace(/[&<>]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;"}[c]})}
function short(x,n){x=String(x==null?"":x);return x.length>n?x.slice(0,n)+"…":x}
function state(id){if(!S.st[id])S.st[id]={seen:{},codes:[],done:0,ok:0,no:0,iv:0,total:0};return S.st[id]}

function draw(id,st,force){
  var cv=el("cv-"+id);if(!cv||!st.total)return;
  var m=S.models.filter(function(x){return x.id===id})[0]||{};
  var step=(m.status==="进行中")?4:2,cell=step-1,w=cv.parentNode.clientWidth-36;
  var cols=Math.max(1,Math.floor(w/step)),rows=Math.max(1,Math.ceil(st.total/cols));
  if(!force&&cv._step===step&&cv._w===w)return;
  cv._step=step;cv._w=w;cv._cols=cols;cv.width=w;cv.height=rows*step+1;
  var g=cv.getContext("2d");g.fillStyle=COLORS[0];
  for(var i=0;i<st.total;i++)g.fillRect((i%cols)*step,Math.floor(i/cols)*step,cell,cell);
  for(var i=0;i<st.codes.length;i++){g.fillStyle=COLORS[st.codes[i]];g.fillRect((i%cols)*step,Math.floor(i/cols)*step,cell,cell)}
}
function cell(id,st,i,c){
  var cv=el("cv-"+id),g=cv.getContext("2d");
  g.fillStyle=COLORS[c];g.fillRect((i%cv._cols)*cv._step,Math.floor(i/cv._cols)*cv._step,cv._step-1,cv._step-1);
}
function texts(id,st){
  var m=S.models.filter(function(x){return x.id===id})[0]||{};
  el("d-"+id).textContent=st.done;el("p-"+id).textContent=pct(st.done,st.total);
  el("b-"+id).style.width=pct(st.done,st.total);
  el("ok-"+id).textContent=st.ok;el("no-"+id).textContent=st.no;el("iv-"+id).textContent=st.iv;
  el("s-"+id).textContent=m.status||"";
  el("s-"+id).className="st "+(m.status==="完成"?"st-done":(m.status==="进行中"?"st-run":(m.status==="失败"?"st-bad":"")));
  el("sp-"+id).textContent=m.rate?("速度 "+m.rate.toFixed(2)+" 题/秒"):"";
  el("et-"+id).textContent=(m.eta&&!m.wait_in)?("预计还需 "+fmt(m.eta)):(m.wait_in?("约 "+Math.ceil(m.wait_in)+" 秒后补测"):"");
}
function cards(){
  if(S.models.length&&el("c-"+S.models[0].id))return;
  el("list").innerHTML=S.models.map(function(m){
    var i=esc(m.id);
    return '<div class="card" id="c-'+i+'"><div class="top"><span><span class="name">'+esc(m.name)+'</span><span class="sub">'+i+'</span></span><span class="st" id="s-'+i+'"></span></div>'+
    '<div class="big"><span class="n" id="d-'+i+'">0</span><span class="of">/ <span id="t-'+i+'">0</span> 题</span><span class="pc" id="p-'+i+'">0%</span>'+
    '<span class="k">答对 <b id="ok-'+i+'">0</b></span><span class="k">答错 <b id="no-'+i+'">0</b></span><span class="k">无效 <b id="iv-'+i+'">0</b></span></div>'+
    '<div class="bar"><i id="b-'+i+'"></i></div><canvas id="cv-'+i+'"></canvas>'+
    '<div class="num"><span id="sp-'+i+'"></span><span id="et-'+i+'"></span></div></div>';
  }).join("");
}
function snap(d){
  S.models=d.models;cards();
  el("meta").textContent=d.folder+"　|　题库范围："+d.split_label+"　|　已运行 "+fmt(d.elapsed)+(d.finished?"　|　已结束":"");
  el("totn").textContent=d.overall_done;el("toto").textContent="/ "+d.overall_total+" 道题";
  el("totpc").textContent=pct(d.overall_done,d.overall_total);
  el("totbar").style.width=pct(d.overall_done,d.overall_total);
  el("toteta").textContent=(!d.finished&&d.eta_total)?("按当前速度预计还需 "+fmt(d.eta_total)):(d.overall_total?"":"正在准备试卷…");
  d.models.forEach(function(m){
    if(m.run_id)S.byRun[m.run_id]=m.id;
    var st=state(m.id);st.total=m.total||st.total;
    if(m.done!==undefined)st.done=m.done;
    texts(m.id,st);draw(m.id,st,false);
  });
}
function item(ev){
  var id=S.byRun[ev.run];if(!id)return;
  var st=state(id);if(st.seen[ev.id])return;
  st.seen[ev.id]=1;st.codes.push(ev.c);
  if(ev.c===1)st.ok++;else if(ev.c===2)st.no++;else st.iv++;
  st.done++;draw(id,st,false);cell(id,st,st.codes.length-1,ev.c);texts(id,st);
  var n=el("d-"+id);n.classList.remove("hit");void n.offsetWidth;n.classList.add("hit");
  el("totn").textContent=String(parseInt(el("totn").textContent||"0",10)+1);
  var name=(S.models.filter(function(x){return x.id===id})[0]||{}).name||id;
  var mark=ev.c===1?"✓":(ev.c===2?"✗":"!");
  var row=document.createElement("div");row.className="f";
  row.innerHTML='<span class="fb c'+ev.c+'">'+mark+'</span><span class="fm">'+esc(name)+'</span><span class="ft">'+esc(ev.q)+'</span>'+
    '<span class="fs" title="'+esc(ev.s)+'">'+esc(ev.s)+'</span><span class="fa">模型答案 <b>'+esc(short(ev.p,26))+'</b>　正确答案 <b>'+esc(short(ev.g,26))+'</b></span>';
  var feed=el("feed");if(!S.feeds)feed.innerHTML="";
  feed.insertBefore(row,feed.firstChild);S.feeds++;
  while(feed.children.length>40)feed.removeChild(feed.lastChild);
}
var ES=new EventSource("/api/events");
ES.onerror=function(){el("meta").textContent="连不上评测脚本：它可能已经结束，或者被关闭了。进度以控制台窗口为准。";};
ES.onmessage=function(e){
  var d=JSON.parse(e.data);
  if(d.type==="item")item(d);
  else if(d.type==="snapshot")snap(d);
  else if(d.type==="hello"){
    fetch("/api/history").then(function(r){return r.json()}).then(function(h){
      Object.keys(h).forEach(function(id){
        var st=state(id);st.seen={};st.codes=[];st.ok=st.no=st.iv=0;
        h[id].forEach(function(x){st.seen[x[0]]=1;st.codes.push(x[1]);if(x[1]===1)st.ok++;else if(x[1]===2)st.no++;else st.iv++});
        st.done=st.codes.length;texts(id,st);draw(id,st,true);
      });
    });
  }
};
</script></body></html>
"""

CLIENTS = []
CLIENT_LOCK = threading.Lock()
STORE = None       # ProgressStore，供页面读取已完成的作答


def broadcast(event):
    """把一条消息推送给所有打开着的进度页面。"""
    with CLIENT_LOCK:
        targets = list(CLIENTS)
    for target in targets:
        try:
            target.put_nowait(event)
        except queue.Full:
            pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _reply(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/events"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            mailbox = queue.Queue(maxsize=5000)
            with CLIENT_LOCK:
                CLIENTS.append(mailbox)
            try:
                mailbox.put_nowait({"type": "hello"})       # 让页面先拉取已经答完的题
                while True:
                    try:
                        event = mailbox.get(timeout=2)
                    except queue.Empty:
                        event = {"type": "ping"}
                    self.wfile.write(b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                with CLIENT_LOCK:
                    if mailbox in CLIENTS:
                        CLIENTS.remove(mailbox)
        elif self.path.startswith("/api/history"):
            history = {}
            if STORE is not None:
                for row in LIVE["models"]:
                    if row.get("run_id"):
                        history[row["id"]] = [
                            [it.get("question_id"), 1 if it.get("is_correct") else (2 if it.get("is_correct") is not None else 3)]
                            for it in STORE.get_items(row["run_id"])]
            self._reply(json.dumps(history, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        elif self.path.startswith("/api/progress"):
            body = json.dumps(dict(LIVE, elapsed=time.time() - LIVE["started"]), ensure_ascii=False).encode("utf-8")
            self._reply(body, "application/json; charset=utf-8")
        else:
            self._reply(PAGE.encode("utf-8"), "text/html; charset=utf-8")

    def log_message(self, *args):
        pass


def start_progress_server(port, store_base):
    """在本机开一个只读的进度页面；端口被占用时自动往后找。"""
    global STORE
    STORE = store_base
    for candidate in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), _Handler)
        except OSError:
            continue
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{candidate}/"
    return None


def keep_awake():
    """评测期间阻止系统因闲置而睡眠；仅在 Windows 生效，失败时不影响评测。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:
        pass


