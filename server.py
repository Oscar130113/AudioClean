#!/usr/bin/env python3
"""AudioClean 本地网页服务（仅监听 127.0.0.1:8891）。

启动：
  venv/bin/python server.py
浏览器打开 http://127.0.0.1:8891
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HOST = "127.0.0.1"
PORT = 8891
URL_STR = f"http://{HOST}:{PORT}"
BASE_DIR = Path(__file__).resolve().parent
CLEAN_PY = BASE_DIR / "clean.py"
MAX_BYTES = 500 * 1024 * 1024  # 500 MB

MODES = {
    "standard": {"label": "标准降噪", "denoise": 0.75, "music": False, "clarity": True},
    "strong": {"label": "强力降噪", "denoise": 1.0, "music": False, "clarity": True},
    "music": {"label": "去背景音乐 + 降噪", "denoise": 0.55, "music": True, "clarity": True},
}

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AudioClean · 音频清理工作台</title>
<style>
  :root{
    --bg:#f5f6f8; --surface:#ffffff; --ink:#1d2430; --muted:#6b7688;
    --line:#e5e9f0; --accent:#3b6cf6; --accent-soft:#edf2ff;
    --ok:#18a06b; --ok-soft:#e8f8f1; --err:#d64545; --err-soft:#fdecec;
    --shadow:0 10px 32px rgba(24,38,68,.06); --radius:18px;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    background:radial-gradient(1000px 420px at 50% -180px,#e3ecff 0%,transparent 70%),var(--bg);
    color:var(--ink);min-height:100vh;padding:40px 20px 64px;-webkit-font-smoothing:antialiased}
  .wrap{max-width:880px;margin:0 auto}
  header{text-align:center;margin-bottom:30px}
  .brand{display:inline-flex;align-items:center;gap:10px;font-size:13px;font-weight:600;letter-spacing:.08em;
    color:var(--accent);background:var(--accent-soft);padding:6px 14px;border-radius:999px;margin-bottom:14px}
  .brand svg{width:16px;height:16px}
  h1{margin:0;font-size:32px;letter-spacing:-.02em;font-weight:700}
  .sub{margin:10px 0 0;color:var(--muted);font-size:14px}
  .card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);
    box-shadow:var(--shadow);padding:26px;margin-bottom:18px}
  .drop{border:2px dashed #cdd7e8;border-radius:14px;padding:36px 20px;text-align:center;
    background:#fafbfe;cursor:pointer;transition:.2s;position:relative}
  .drop:hover,.drop.drag{border-color:var(--accent);background:var(--accent-soft)}
  .drop input{display:none}
  .drop-icon{width:50px;height:50px;margin:0 auto 12px;border-radius:14px;background:var(--accent-soft);
    color:var(--accent);display:flex;align-items:center;justify-content:center}
  .drop-icon svg{width:26px;height:26px}
  .drop-title{font-size:16px;font-weight:600}
  .drop-hint{font-size:13px;color:var(--muted);margin-top:6px}
  .filebar{display:none;align-items:center;gap:12px;margin-top:14px;padding:12px 14px;
    background:#f7f9fd;border:1px solid var(--line);border-radius:12px}
  .filebar.show{display:flex}
  .filebar .fname{flex:1;min-width:0;font-weight:600;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .filebar .fmeta{color:var(--muted);font-size:12px;white-space:nowrap}
  .clear-btn{border:0;background:transparent;color:var(--muted);font-size:18px;cursor:pointer;padding:0 4px;line-height:1}
  .section-title{font-size:13px;font-weight:700;color:var(--muted);letter-spacing:.04em;margin:0 0 14px}
  .modes{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
  .mode{border:1.5px solid var(--line);border-radius:14px;padding:16px;cursor:pointer;transition:.18s;background:#fff}
  .mode:hover{border-color:#b9c9ee}
  .mode.active{border-color:var(--accent);background:var(--accent-soft);box-shadow:0 0 0 3px rgba(59,108,246,.08)}
  .mode .mt{font-size:15px;font-weight:700;display:flex;align-items:center;gap:8px}
  .mode .mt .dot{width:9px;height:9px;border-radius:50%;border:2px solid #c6d0e2;flex:none}
  .mode.active .mt .dot{border-color:var(--accent);background:var(--accent)}
  .mode .md{font-size:12px;color:var(--muted);line-height:1.55;margin-top:8px}
  .mode .badge{display:inline-block;font-size:10px;padding:2px 7px;border-radius:6px;background:#e9eef8;color:#52627a;margin-left:auto}
  .actions{margin-top:20px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
  button.primary{background:var(--accent);color:#fff;border:0;border-radius:12px;padding:13px 28px;
    font-size:15px;font-weight:600;cursor:pointer;transition:.18s;box-shadow:0 6px 16px rgba(59,108,246,.25)}
  button.primary:hover:not(:disabled){background:#2c5be0;transform:translateY(-1px)}
  button.primary:disabled{opacity:.55;cursor:not-allowed;transform:none}
  .elapsed{color:var(--muted);font-size:13px}
  .progress-wrap{display:none;margin-top:18px}
  .progress-wrap.show{display:block}
  .phead{display:flex;justify-content:space-between;font-size:13px;margin-bottom:8px}
  .pmsg{font-weight:600}
  .ppct{color:var(--accent);font-variant-numeric:tabular-nums;font-weight:700}
  .bar{height:8px;background:#e9edf5;border-radius:999px;overflow:hidden}
  .bar>div{height:100%;width:0;background:linear-gradient(90deg,#5b8bff,#3b6cf6);border-radius:999px;transition:width .35s ease}
  .alert{display:none;margin-top:16px;padding:12px 14px;border-radius:12px;font-size:13px;line-height:1.6}
  .alert.show{display:block}
  .alert.err{background:var(--err-soft);color:#a32d2d;border:1px solid #f7c7c7}
  .result{display:none}
  .result.show{display:block}
  .result-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:18px;flex-wrap:wrap;gap:10px}
  .ok-pill{display:inline-flex;align-items:center;gap:7px;background:var(--ok-soft);color:var(--ok);
    font-size:13px;font-weight:700;padding:6px 13px;border-radius:999px}
  .dl{background:var(--ink);color:#fff;text-decoration:none;border-radius:11px;padding:10px 18px;
    font-size:13px;font-weight:600;display:inline-flex;align-items:center;gap:7px;transition:.18s}
  .dl:hover{background:#333e50}
  .players{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:18px}
  .player{background:#fafbfe;border:1px solid var(--line);border-radius:14px;padding:14px}
  .plabel{font-size:12px;font-weight:700;color:var(--muted);margin-bottom:10px;display:flex;align-items:center;gap:6px}
  .plabel.after{color:var(--ok)}
  audio{width:100%;height:40px;display:block}
  .metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
  .metric{background:#fafbfe;border:1px solid var(--line);border-radius:12px;padding:12px 14px}
  .metric .mk{font-size:11px;color:var(--muted)}
  .metric .mv{font-size:14px;font-weight:700;margin-top:5px;font-variant-numeric:tabular-nums}
  .metric .delta{font-size:11px;color:var(--muted);margin-top:3px}
  footer{text-align:center;color:#98a3b5;font-size:12px;margin-top:28px}
  @media(max-width:700px){
    .modes{grid-template-columns:1fr}.players{grid-template-columns:1fr}.metrics{grid-template-columns:repeat(2,1fr)}
    h1{font-size:26px}body{padding:24px 14px 48px}.card{padding:18px}
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 12h2l2-6 3 12 3-9 2 5 2-2h4"/></svg>
      AudioClean
    </div>
    <h1>让每一段人声更干净</h1>
    <p class="sub">温和降噪 · 去除杂音与背景音 · 清晰化与响度归一化 · 全程本地处理，文件不上传云端</p>
  </header>

  <div class="card">
    <div class="section-title">1 · 选择音频</div>
    <div class="drop" id="drop">
      <input type="file" id="file" accept="audio/*,.mp3,.m4a,.wav,.mp4,.flac,.aac,.ogg,.mov">
      <div class="drop-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4m0 0L7 9m5-5l5 5"/><path d="M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2"/></svg></div>
      <div class="drop-title">拖拽音频到此处，或点击选择文件</div>
      <div class="drop-hint">支持 MP3 / M4A / WAV / MP4 / FLAC 等格式，最大 500 MB</div>
    </div>
    <div class="filebar" id="filebar">
      <div class="fname" id="fname"></div>
      <div class="fmeta" id="fmeta"></div>
      <button class="clear-btn" id="clearfile" title="移除文件">×</button>
    </div>

    <div style="margin-top:24px" class="section-title">2 · 选择清理模式</div>
    <div class="modes" id="modes">
      <div class="mode active" data-mode="standard">
        <div class="mt"><span class="dot"></span>标准降噪<span class="badge">推荐</span></div>
        <div class="md">两轮温和频谱门限降噪，去除环境底噪、电流声，保留自然音色。适合大多数录音。</div>
      </div>
      <div class="mode" data-mode="strong">
        <div class="mt"><span class="dot"></span>强力降噪</div>
        <div class="md">按已验证的最大强度（0.85 / 0.60）降噪，适合明显嘈杂的环境，仍控制失真。</div>
      </div>
      <div class="mode" data-mode="music">
        <div class="mt"><span class="dot"></span>去背景音乐 + 降噪</div>
        <div class="md">先用 Demucs 分离人声去除 BGM，再做轻柔降噪。CPU 分离耗时较长。</div>
      </div>
    </div>

    <div class="actions">
      <button class="primary" id="start" disabled>开始清理</button>
      <span class="elapsed" id="elapsed"></span>
    </div>

    <div class="progress-wrap" id="progressWrap">
      <div class="phead"><span class="pmsg" id="pmsg">准备中…</span><span class="ppct" id="ppct">0%</span></div>
      <div class="bar"><div id="pbar"></div></div>
    </div>
    <div class="alert" id="alert"></div>
  </div>

  <div class="card result" id="result">
    <div class="result-head">
      <div class="ok-pill">✓ 清理完成 · 24kHz 单声道 WAV</div>
      <a class="dl" id="download" href="#">↓ 下载清理后的音频</a>
    </div>
    <div class="players">
      <div class="player"><div class="plabel">○ 处理前（原始文件）</div><audio id="beforeAudio" controls preload="metadata"></audio></div>
      <div class="player"><div class="plabel after">● 处理后（清理结果）</div><audio id="afterAudio" controls preload="metadata"></audio></div>
    </div>
    <div class="section-title">指标对比</div>
    <div class="metrics" id="metrics"></div>
  </div>

  <footer>AudioClean · 本地独立运行 · 处理链：噪声谱估计 → 两轮频谱门限降噪 → 高通 / 清晰化 / 响度归一化</footer>
</div>
<script>
const $ = id => document.getElementById(id);
let selectedFile = null, mode = 'standard', jobId = null, pollTimer = null, startedAt = 0, tickTimer = null;

function fmtSize(n){ return n<1024*1024 ? (n/1024).toFixed(0)+' KB' : (n/1048576).toFixed(1)+' MB'; }
function fmtDur(s){ if(!isFinite(s)) return ''; const m=Math.floor(s/60), r=Math.round(s%60); return m+':'+String(r).padStart(2,'0'); }

function setFile(f){
  selectedFile = f || null;
  if(!f){ $('filebar').classList.remove('show'); $('start').disabled = true; return; }
  $('fname').textContent = f.name;
  $('fmeta').textContent = fmtSize(f.size);
  $('filebar').classList.add('show');
  $('start').disabled = false;
  $('alert').classList.remove('show','err');
  $('result').classList.remove('show');
  const url = URL.createObjectURL(f);
  const a = new Audio(url);
  a.onloadedmetadata = () => { $('fmeta').textContent = fmtSize(f.size)+' · '+fmtDur(a.duration); URL.revokeObjectURL(url); };
  a.onerror = () => URL.revokeObjectURL(url);
}

$('drop').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', e => setFile(e.target.files[0]));
$('clearfile').addEventListener('click', e => { e.stopPropagation(); $('file').value=''; setFile(null); });
['dragenter','dragover'].forEach(ev => $('drop').addEventListener(ev, e => { e.preventDefault(); $('drop').classList.add('drag'); }));
['dragleave','drop'].forEach(ev => $('drop').addEventListener(ev, e => { e.preventDefault(); $('drop').classList.remove('drag'); }));
$('drop').addEventListener('drop', e => { const f=e.dataTransfer.files[0]; if(f) setFile(f); });

document.querySelectorAll('.mode').forEach(el => el.addEventListener('click', () => {
  document.querySelectorAll('.mode').forEach(x => x.classList.remove('active'));
  el.classList.add('active'); mode = el.dataset.mode;
}));

function showAlert(msg){ $('alert').textContent = msg; $('alert').classList.add('show','err'); }
function setProgress(pct, msg){
  $('progressWrap').classList.add('show');
  $('ppct').textContent = Math.max(0,Math.min(100,Math.round(pct)))+'%';
  $('pbar').style.width = Math.max(0,Math.min(100,pct))+'%';
  if(msg) $('pmsg').textContent = msg;
}
function stopTimers(){ clearInterval(pollTimer); clearInterval(tickTimer); pollTimer=tickTimer=null; }

async function poll(){
  try{
    const r = await fetch('/api/status?id='+encodeURIComponent(jobId));
    const d = await r.json();
    if(d.progress != null) setProgress(d.progress, d.message);
    if(d.status === 'done'){
      stopTimers(); $('start').disabled = false; $('start').textContent = '重新清理';
      renderResult(d);
    } else if(d.status === 'error'){
      stopTimers(); $('start').disabled = false; $('start').textContent = '开始清理';
      showAlert(d.error || '处理失败，请重试');
    }
  }catch(err){ stopTimers(); $('start').disabled=false; showAlert('轮询状态失败：'+err.message); }
}

function renderResult(d){
  const m = d.metrics, a = m.input, b = m.output;
  $('beforeAudio').src = d.input_url;
  $('afterAudio').src = d.output_url;
  $('download').href = d.download_url;
  $('download').download = d.download_name;
  const lufs = v => v==null ? 'N/A' : v.toFixed(1)+' LUFS';
  const cards = [
    ['综合响度', lufs(b.lufs), lufs(a.lufs)+' → '+lufs(b.lufs)],
    ['RMS 电平', b.rms_dbfs.toFixed(2)+' dBFS', a.rms_dbfs.toFixed(2)+' → '+b.rms_dbfs.toFixed(2)],
    ['峰值电平', b.peak_dbfs.toFixed(2)+' dBFS', a.peak_dbfs.toFixed(2)+' → '+b.peak_dbfs.toFixed(2)],
    ['输出规格', (b.sample_rate/1000)+' kHz 单声道', '时长 '+b.duration_s.toFixed(1)+' 秒 · PCM_16']
  ];
  $('metrics').innerHTML = cards.map(c =>
    '<div class="metric"><div class="mk">'+c[0]+'</div><div class="mv">'+c[1]+'</div><div class="delta">'+c[2]+'</div></div>'
  ).join('');
  $('result').classList.add('show');
  $('result').scrollIntoView({behavior:'smooth', block:'nearest'});
}

$('start').addEventListener('click', async () => {
  if(!selectedFile) return;
  $('start').disabled = true; $('start').textContent = '处理中…';
  $('alert').classList.remove('show','err'); $('result').classList.remove('show');
  setProgress(2, '正在上传音频…');
  startedAt = Date.now();
  tickTimer = setInterval(() => {
    const s = Math.floor((Date.now()-startedAt)/1000);
    $('elapsed').textContent = '已用时 '+s+' 秒';
  }, 1000);
  try{
    const resp = await fetch('/api/clean?mode='+encodeURIComponent(mode), {
      method:'POST',
      headers:{'Content-Type':'application/octet-stream','X-Filename':encodeURIComponent(selectedFile.name)},
      body: selectedFile
    });
    const data = await resp.json();
    if(!resp.ok || !data.ok){ throw new Error(data.error || '上传失败'); }
    jobId = data.job_id;
    pollTimer = setInterval(poll, 450);
    poll();
  }catch(err){
    stopTimers(); $('start').disabled=false; $('start').textContent='开始清理';
    showAlert(err.message);
  }
});
</script>
</body>
</html>
"""


class Job:
    def __init__(self, job_id: str, original_name: str, mode: str, work_dir: Path):
        self.id = job_id
        self.original_name = original_name
        self.mode = mode
        self.work_dir = work_dir
        self.src = work_dir / "input.bin"
        self.out = work_dir / "cleaned.wav"
        self.status = "running"  # running | done | error
        self.progress = 2
        self.message = "正在上传音频…"
        self.error: str | None = None
        self.metrics: dict | None = None
        self.created = time.time()

    def to_dict(self) -> dict:
        d = {
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
        }
        if self.status == "done":
            d.update({
                "metrics": self.metrics,
                "input_url": f"/api/file/{self.id}?kind=input",
                "output_url": f"/api/file/{self.id}?kind=output",
                "download_url": f"/api/download/{self.id}",
                "download_name": f"{Path(self.original_name).stem}-cleaned.wav",
            })
        elif self.status == "error":
            d["error"] = self.error
        return d


class JobStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs: dict[str, Job] = {}
        self.root = Path(tempfile.mkdtemp(prefix="audioclean-web-"))

    def add(self, job: Job) -> None:
        with self.lock:
            # 只保留最近 20 个任务，自动清理旧临时目录
            while len(self.jobs) >= 20:
                oldest = min(self.jobs.values(), key=lambda j: j.created)
                del self.jobs[oldest.id]
                _rmtree_quiet(oldest.work_dir)
            self.jobs[job.id] = job

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)


def _rmtree_quiet(path: Path) -> None:
    import shutil
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


STORE = JobStore()


def run_job(job: Job) -> None:
    cfg = MODES[job.mode]
    cmd = [
        sys.executable, str(CLEAN_PY), str(job.src), "-o", str(job.out),
        "--denoise", str(cfg["denoise"]), "--json",
    ]
    if cfg["music"]:
        cmd.append("--music")
    if cfg["clarity"]:
        cmd.append("--clarity")
    else:
        cmd.append("--no-clarity")

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["AUDIOCLEAN_PROGRESS"] = "1"
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(BASE_DIR), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        assert proc.stderr is not None and proc.stdout is not None

        def read_stderr() -> None:
            for line in proc.stderr:
                m = re.search(r"\[\s*(\d+)%\]\s*(.+)", line)
                if m:
                    job.progress = int(m.group(1))
                    job.message = m.group(2).strip()
                elif "%|" in line or "separat" in line.lower():
                    # Demucs 进度条阶段（12%~25%）
                    job.progress = max(job.progress, 16)
                    job.message = "Demucs 正在分离背景音乐…"

        t = threading.Thread(target=read_stderr, daemon=True)
        t.start()
        stdout, _ = proc.communicate()
        t.join(timeout=2)

        if proc.returncode != 0:
            raise RuntimeError("音频处理失败，请确认文件格式有效且已安装所需依赖")

        result = None
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    result = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
        if not result or not result.get("ok"):
            raise RuntimeError((result or {}).get("error", "未获得有效处理结果"))
        if not job.out.is_file():
            raise RuntimeError("输出文件未生成")

        job.metrics = result["metrics"]
        job.progress = 100
        job.message = "处理完成"
        job.status = "done"
    except Exception as exc:
        job.status = "error"
        job.error = str(exc)
        job.message = "处理失败"


class Handler(BaseHTTPRequestHandler):
    server_version = "AudioClean/1.0"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[web] " + (fmt % args) + "\n")

    def _send(self, code: int, body: bytes, ctype: str,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj: dict, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _serve_file(self, path: Path, download_name: str | None = None) -> None:
        if not path.is_file():
            self._json({"ok": False, "error": "文件不存在"}, 404)
            return
        size = path.stat().st_size
        extra = {"Accept-Ranges": "bytes"}
        if download_name:
            from urllib.parse import quote
            extra["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(download_name)
        ctype = "audio/wav" if path.suffix.lower() == ".wav" else "application/octet-stream"
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m:
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else size - 1
                start = max(0, min(start, size - 1))
                end = max(start, min(end, size - 1))
                length = end - start + 1
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                for k, v in extra.items():
                    if k != "Accept-Ranges":
                        self.send_header(k, v)
                self.end_headers()
                with path.open("rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        with path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def do_GET(self) -> None:
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        if path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/health":
            self._json({"ok": True, "service": "AudioClean"})
        elif path == "/api/status":
            job = STORE.get((qs.get("id") or [""])[0])
            if not job:
                self._json({"ok": False, "error": "任务不存在"}, 404)
            else:
                self._json(job.to_dict())
        elif path.startswith("/api/file/"):
            job = STORE.get(path.rsplit("/", 1)[-1])
            kind = (qs.get("kind") or [""])[0]
            if not job or kind not in ("input", "output"):
                self._json({"ok": False, "error": "文件不存在"}, 404)
            else:
                self._serve_file(job.src if kind == "input" else job.out)
        elif path.startswith("/api/download/"):
            job = STORE.get(path.rsplit("/", 1)[-1])
            if not job or job.status != "done":
                self._json({"ok": False, "error": "文件尚未就绪"}, 404)
            else:
                self._serve_file(job.out, f"{Path(job.original_name).stem}-cleaned.wav")
        else:
            self._json({"ok": False, "error": "未找到"}, 404)

    def do_POST(self) -> None:
        u = urlparse(self.path)
        if u.path != "/api/clean":
            self._json({"ok": False, "error": "未找到"}, 404)
            return
        mode = (parse_qs(u.query).get("mode") or ["standard"])[0]
        if mode not in MODES:
            self._json({"ok": False, "error": "不支持的处理模式"}, 400)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json({"ok": False, "error": "无效的 Content-Length"}, 400)
            return
        if length <= 0 or length > MAX_BYTES:
            self._json({"ok": False, "error": "文件为空或超过 500 MB 限制"}, 400)
            return

        raw_name = unquote(self.headers.get("X-Filename", "input.wav"))
        safe_name = re.sub(r"[/\\]+", "_", raw_name).strip() or "input.wav"
        suffix = Path(safe_name).suffix.lower()
        if suffix not in {".mp3", ".m4a", ".wav", ".mp4", ".flac", ".aac", ".ogg", ".mov", ".webm", ".wma", ".aiff", ".opus"}:
            self._json({"ok": False, "error": f"暂不支持的文件类型：{suffix or '无扩展名'}"}, 400)
            return

        job_id = uuid.uuid4().hex[:12]
        work = STORE.root / job_id
        work.mkdir(parents=True, exist_ok=True)
        job = Job(job_id, safe_name, mode, work)
        job.src = work / ("input" + suffix)
        remaining = length
        try:
            with job.src.open("wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
            if remaining > 0:
                raise IOError("上传未完成")
        except Exception as exc:
            _rmtree_quiet(work)
            self._json({"ok": False, "error": f"上传失败：{exc}"}, 400)
            return

        STORE.add(job)
        threading.Thread(target=run_job, args=(job,), daemon=True).start()
        self._json({"ok": True, "job_id": job_id, "mode": MODES[mode]["label"]})


def main() -> None:
    if not CLEAN_PY.is_file():
        print(f"错误：找不到 {CLEAN_PY}", file=sys.stderr)
        raise SystemExit(1)
    # 若已有实例在运行，直接退出（启动器会转而打开浏览器）
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/api/health", timeout=1) as resp:
            if b'"ok"' in resp.read():
                print(f"AudioClean 已在 {URL_STR} 运行，无需重复启动", flush=True)
                return
    except Exception:
        pass

    ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as exc:
        print(f"错误：端口 {PORT} 被占用且服务无响应（{exc}），请检查进程后重试", file=sys.stderr)
        raise SystemExit(1)
    print(f"AudioClean 已启动：{URL_STR}", flush=True)
    print("按 Ctrl+C 停止服务", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _rmtree_quiet(STORE.root)


if __name__ == "__main__":
    main()
