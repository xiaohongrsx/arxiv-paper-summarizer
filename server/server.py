import asyncio
import json
import re
import sys
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        print(
            "Error: config.json not found.\n"
            "Copy config.example.json to config.json and fill in your paths."
        )
        sys.exit(1)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


config = load_config()
PAPER_DIR = Path(config["paper_dir"])
CURSOR_WORKSPACE = Path(config["cursor_workspace"])
SERVER_PORT = int(config.get("server_port", 18090))
AGENT_CMD = config.get("agent_command", "agent")
AGENT_MODEL = config.get("agent_model", "")

PAPER_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Arxiv Paper Summarizer")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

tasks: dict[str, dict] = {}


class SummarizeRequest(BaseModel):
    url: str


def extract_arxiv_id(url: str) -> str:
    match = re.search(r"(\d{4}\.\d{4,5})(v\d+)?", url)
    if match:
        return match.group(0)
    return url.rstrip("/").split("/")[-1].replace(".pdf", "")


async def download_pdf(url: str, save_path: Path) -> None:
    if "/abs/" in url:
        url = url.replace("/abs/", "/pdf/")
    if not url.endswith(".pdf"):
        url += ".pdf"

    async with httpx.AsyncClient(follow_redirects=True, timeout=120.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        save_path.write_bytes(resp.content)


async def trigger_cursor_agent(pdf_filename: str) -> None:
    pdf_path = PAPER_DIR / pdf_filename
    prompt = f"请帮我总结这篇论文 {pdf_path}"

    cmd_parts = [
        AGENT_CMD,
        "-p",
        "--force",
        "--trust",
        "--workspace",
        str(CURSOR_WORKSPACE),
    ]
    if AGENT_MODEL:
        cmd_parts += ["--model", AGENT_MODEL]
    cmd_parts.append(prompt)

    if sys.platform == "win32":
        import shlex

        cmd_str = " ".join(f'"{c}"' if " " in c else c for c in cmd_parts)
        process = await asyncio.create_subprocess_shell(
            cmd_str,
            cwd=str(CURSOR_WORKSPACE),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    else:
        process = await asyncio.create_subprocess_exec(
            *cmd_parts,
            cwd=str(CURSOR_WORKSPACE),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        err_msg = stderr.decode(errors="replace")
        print(f"[agent error] {err_msg[:500]}")
        raise RuntimeError(f"Agent exited with code {process.returncode}")
    else:
        print(f"[agent done] {stdout.decode(errors='replace')[:200]}")


@app.post("/summarize")
async def summarize(req: SummarizeRequest):
    arxiv_id = extract_arxiv_id(req.url)
    pdf_filename = f"{arxiv_id}.pdf"
    pdf_path = PAPER_DIR / pdf_filename

    try:
        await download_pdf(req.url, pdf_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PDF download failed: {e}")

    task = asyncio.create_task(trigger_cursor_agent(pdf_filename))
    tasks[arxiv_id] = {
        "status": "running",
        "filename": pdf_filename,
        "task": task,
    }

    def on_done(t):
        if t.exception():
            tasks[arxiv_id]["status"] = "failed"
            print(f"[task failed] {arxiv_id}: {t.exception()}")
        else:
            tasks[arxiv_id]["status"] = "completed"
            print(f"[task done] {arxiv_id}")

    task.add_done_callback(on_done)

    return {
        "status": "started",
        "arxiv_id": arxiv_id,
        "filename": pdf_filename,
        "message": "PDF downloaded. Cursor Agent is summarizing...",
    }


@app.get("/status/{arxiv_id}")
async def get_status(arxiv_id: str):
    if arxiv_id not in tasks:
        raise HTTPException(status_code=404, detail="Task not found")
    info = tasks[arxiv_id]
    return {
        "arxiv_id": arxiv_id,
        "status": info["status"],
        "filename": info["filename"],
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    print(f"Paper dir:   {PAPER_DIR}")
    print(f"Workspace:   {CURSOR_WORKSPACE}")
    print(f"Listening on http://127.0.0.1:{SERVER_PORT}")
    uvicorn.run(app, host="127.0.0.1", port=SERVER_PORT)
