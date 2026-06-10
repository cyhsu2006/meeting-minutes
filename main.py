import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

import whisper
from docx import Document
from docx.shared import Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
STATIC_DIR = BASE_DIR / "static"

for d in (UPLOAD_DIR, OUTPUT_DIR, STATIC_DIR):
    d.mkdir(exist_ok=True)

APP_PASSWORD    = os.environ.get("APP_PASSWORD", "changeme")
LLM_BACKEND     = os.environ.get("LLM_BACKEND", "ollama")   # "ollama" | "claude"
OLLAMA_URL      = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL    = os.environ.get("OLLAMA_MODEL", "qwen3.5:7b")
CLAUDE_MODEL    = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6")
WHISPER_MODEL_SIZE = os.environ.get("WHISPER_MODEL", "base")

app = FastAPI(title="會議紀錄產生器")
app.mount("/static",  StaticFiles(directory=str(STATIC_DIR)),  name="static")
app.mount("/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")

jobs: dict[str, dict] = {}
_whisper_model = None

def get_whisper_model():
    global _whisper_model
    if _whisper_model is None:
        _whisper_model = whisper.load_model(WHISPER_MODEL_SIZE)
    return _whisper_model


MINUTES_PROMPT = """你是一位專業的會議紀錄撰寫員。請根據以下會議逐字稿，整理出正式的會議紀錄。

【格式要求】
請嚴格按照以下格式輸出，不要輸出其他內容：

標題：[從內容推斷專案/會議名稱] 會議紀錄

說明：
[一段話說明本次會議目的與概要]

一、會議基本資料
（一）會議名稱：[推斷或從逐字稿中提取]
（二）會議時間：[如逐字稿有提及則填入，否則填「請補充」]
（三）會議地點：[如有提及則填入，否則填「線上召開」]
（四）出席人員：
　　[公司/單位]：[人名] 等

二、會議重點事項
（一）[議題名稱]：[詳細說明討論內容、技術細節、問題與解法等]
（二）[議題名稱]：[詳細說明]
…（依實際討論議題數量列出，每項要有足夠的細節）

三、決議事項
（一）[決議內容]
（二）[決議內容]
…

四、後續辦理事項
（一）[負責單位/人員]：[待辦事項]，[期限如有提及]
（二）[負責單位/人員]：[待辦事項]
…

五、結語
[總結本次會議成果與後續方向的一段話]

【逐字稿】
{transcript}

請直接輸出會議紀錄內容，不要加任何前言或解釋。"""


async def run_transcription(audio_path: str, job_id: str) -> str:
    jobs[job_id].update({"status": "transcribing", "progress": 15,
                          "message": "語音轉文字中…（2小時錄音約需10-20分鐘）"})
    model = get_whisper_model()
    result = await asyncio.get_event_loop().run_in_executor(
        None,
        lambda: model.transcribe(audio_path, language="zh", task="transcribe",
                                  initial_prompt="以下是一段中文會議錄音，可能包含中英混雜的技術討論。")
    )
    return result["text"]


async def run_llm_ollama(prompt: str) -> str:
    import httpx
    payload = {"model": OLLAMA_MODEL, "prompt": prompt, "stream": False,
               "options": {"temperature": 0.3, "num_ctx": 32768}}
    async with httpx.AsyncClient(timeout=600) as client:
        resp = await client.post(OLLAMA_URL, json=payload)
        resp.raise_for_status()
        return resp.json()["response"]


async def run_llm_claude(prompt: str) -> str:
    import anthropic
    client = anthropic.AsyncAnthropic()
    msg = await client.messages.create(
        model=CLAUDE_MODEL, max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )
    return msg.content[0].text


async def run_llm(transcript: str, job_id: str) -> str:
    jobs[job_id].update({"status": "summarizing", "progress": 70, "message": "AI 整理會議紀錄中…"})
    prompt = MINUTES_PROMPT.format(transcript=transcript)
    if LLM_BACKEND == "claude":
        return await run_llm_claude(prompt)
    return await run_llm_ollama(prompt)


def build_docx(minutes_text: str, output_path: Path):
    doc = Document()
    lines = minutes_text.strip().splitlines()
    title_line = ""
    body_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("標題："):
            title_line = stripped.replace("標題：", "").strip()
        else:
            body_lines.append(line)

    if title_line:
        t = doc.add_heading(title_line, level=0)
        t.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in t.runs:
            run.font.size = Pt(16)

    section_prefixes = ["說明：", "一、", "二、", "三、", "四、", "五、"]
    for line in body_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if any(stripped.startswith(k) for k in section_prefixes):
            p = doc.add_heading(stripped, level=1)
            for run in p.runs:
                run.font.size = Pt(13)
        elif stripped.startswith("（"):
            p = doc.add_paragraph(stripped)
            p.paragraph_format.left_indent = Pt(20)
            p.paragraph_format.space_after = Pt(4)
        else:
            p = doc.add_paragraph(stripped)
            p.paragraph_format.space_after = Pt(4)
    doc.save(str(output_path))


def build_pdf(minutes_text: str, output_path: Path):
    try:
        import weasyprint
        weasyprint.HTML(string=minutes_to_html(minutes_text)).write_pdf(str(output_path))
        return
    except ImportError:
        pass

    docx_path = output_path.with_suffix(".docx")
    if docx_path.exists():
        result = subprocess.run(
            ["libreoffice", "--headless", "--convert-to", "pdf", str(docx_path),
             "--outdir", str(output_path.parent)],
            capture_output=True, timeout=60
        )
        if result.returncode == 0:
            return

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    cjk_fonts = [
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKtc-Regular.otf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    font_name = "Helvetica"
    for fp in cjk_fonts:
        if Path(fp).exists():
            try:
                pdfmetrics.registerFont(TTFont("CJK", fp))
                font_name = "CJK"
                break
            except Exception:
                pass

    doc_rl = SimpleDocTemplate(str(output_path), pagesize=A4,
                                leftMargin=2*cm, rightMargin=2*cm,
                                topMargin=2*cm, bottomMargin=2*cm)
    story = []
    for line in minutes_text.strip().splitlines():
        stripped = line.strip()
        if not stripped:
            story.append(Spacer(1, 6))
            continue
        style = ParagraphStyle("body", fontName=font_name, fontSize=11, leading=16)
        story.append(Paragraph(stripped.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;"), style))
        story.append(Spacer(1, 2))
    doc_rl.build(story)


def minutes_to_html(text: str) -> str:
    lines = text.strip().splitlines()
    parts = ["""<html><head><meta charset='utf-8'>
<style>
  body { font-family: 'Noto Sans TC','Microsoft JhengHei',sans-serif;
         max-width:800px; margin:40px auto; line-height:1.8; color:#222; }
  h1 { text-align:center; font-size:1.3em; }
  h2 { font-size:1.1em; border-bottom:1px solid #ccc; padding-bottom:4px; margin-top:24px; }
  p  { margin:6px 0; }
  .indent { margin-left:2em; }
</style></head><body>"""]
    for line in lines:
        s = line.strip()
        if not s:
            parts.append("<br>")
        elif s.startswith("標題："):
            parts.append(f"<h1>{s.replace('標題：','')}</h1>")
        elif any(s.startswith(k) for k in ["一、","二、","三、","四、","五、","說明："]):
            parts.append(f"<h2>{s}</h2>")
        elif s.startswith("（"):
            parts.append(f"<p class='indent'>{s}</p>")
        else:
            parts.append(f"<p>{s}</p>")
    parts.append("</body></html>")
    return "\n".join(parts)


async def process_job(job_id: str, audio_path: str, original_filename: str):
    try:
        jobs[job_id].update({"status": "extracting", "message": "提取音軌中…", "progress": 5})

        file_size = os.path.getsize(audio_path) if os.path.exists(audio_path) else 0
        if file_size == 0:
            raise RuntimeError(f"上傳檔案為空或不存在：{audio_path}")

        wav_path = str(UPLOAD_DIR / f"{job_id}_out.wav")
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", audio_path,
            "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav_path,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr_data = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 失敗：{stderr_data.decode(errors='replace')[-500:]}")

        transcript = await run_transcription(wav_path, job_id)
        jobs[job_id]["transcript"] = transcript
        jobs[job_id]["progress"] = 65

        minutes = await run_llm(transcript, job_id)
        jobs[job_id].update({"progress": 85, "message": "產生文件中…"})

        stem = Path(original_filename).stem
        docx_path = OUTPUT_DIR / f"{job_id}_{stem}_會議紀錄.docx"
        pdf_path  = OUTPUT_DIR / f"{job_id}_{stem}_會議紀錄.pdf"

        build_docx(minutes, docx_path)
        build_pdf(minutes, pdf_path)

        jobs[job_id].update({
            "status": "done", "progress": 100, "message": "完成！",
            "minutes": minutes,
            "docx": docx_path.name,
            "pdf": pdf_path.name if pdf_path.exists() else None,
        })
    except Exception as e:
        jobs[job_id].update({"status": "error", "message": f"錯誤：{e}", "progress": 0})
    finally:
        for p in [audio_path, str(UPLOAD_DIR / f"{job_id}_out.wav")]:
            try: os.unlink(p)
            except Exception: pass


@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text() if html_path.exists() else "<h1>找不到靜態檔案</h1>")


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), password: str = Form(...)):
    if hashlib.sha256(password.encode()).hexdigest() != hashlib.sha256(APP_PASSWORD.encode()).hexdigest():
        raise HTTPException(status_code=401, detail="密碼錯誤")

    allowed_exts = {".mp3",".mp4",".wav",".m4a",".ogg",".flac",".mov",".webm",".aac",".wma"}
    ext = Path(file.filename).suffix.lower()
    if ext not in allowed_exts:
        raise HTTPException(status_code=400, detail=f"不支援的格式：{ext}")

    job_id = str(uuid.uuid4())[:8]
    dest = str(UPLOAD_DIR / f"{job_id}{ext}")
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)

    jobs[job_id] = {"status": "queued", "progress": 2, "message": "已接收，排隊中…"}
    asyncio.create_task(process_job(job_id, dest, file.filename))
    return JSONResponse({"job_id": job_id})


@app.get("/api/status/{job_id}")
async def status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    return JSONResponse(jobs[job_id])


@app.get("/api/download/{filename}")
async def download(filename: str, password: str):
    if hashlib.sha256(password.encode()).hexdigest() != hashlib.sha256(APP_PASSWORD.encode()).hexdigest():
        raise HTTPException(status_code=401, detail="密碼錯誤")
    path = OUTPUT_DIR / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="檔案不存在")
    media_type = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  if filename.endswith(".docx") else "application/pdf")
    return FileResponse(str(path), media_type=media_type, filename=filename)
