import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config.json"
DEFAULT_STAGING_DIR = REPO_ROOT / ".tmp" / "tasks"
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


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
AGENT_PROXY = config.get("agent_proxy", "")
STAGING_DIR = Path(config.get("staging_dir", str(DEFAULT_STAGING_DIR)))

PAPER_DIR.mkdir(parents=True, exist_ok=True)
STAGING_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="PDF Paper Summarizer")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

tasks: dict[str, dict] = {}
agent_stats: dict[str, dict] = {}
HISTORY_PATH = PAPER_DIR / "history.json"
_dash_prev_line_len = 0


class SummarizeRequest(BaseModel):
    url: str | None = None
    source_url: str | None = None
    tab_title: str = ""
    page_title: str = ""
    source_kind: str = "direct_pdf"


def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load_history() -> dict[str, dict]:
    if HISTORY_PATH.exists():
        try:
            with open(HISTORY_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_history_entry(task_id: str, **updates) -> dict:
    history = load_history()
    entry = history.get(task_id, {})
    entry.setdefault("task_id", task_id)
    entry.update({k: v for k, v in updates.items() if v is not None})
    entry["updated_at"] = now_str()
    if "created_at" not in entry:
        entry["created_at"] = entry["updated_at"]
    history[task_id] = entry
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    return entry


def sanitize_filename(name: str, fallback: str = "downloaded.pdf") -> str:
    text = unquote(name or "").strip()
    if not text:
        text = fallback
    for ch in '<>:"/\\|?*':
        text = text.replace(ch, "_")
    text = " ".join(text.split())
    if not text:
        text = fallback
    if not text.lower().endswith(".pdf"):
        text += ".pdf"
    return text.rstrip(" .")


def slugify(text: str) -> str:
    chars = []
    for ch in text.lower():
        if ch.isalnum():
            chars.append(ch)
        elif chars and chars[-1] != "-":
            chars.append("-")
    return "".join(chars).strip("-")


def build_task_id(source_url: str) -> str:
    parsed = urlparse(source_url)
    source_name = Path(unquote(parsed.path)).stem or parsed.netloc or "pdf"
    stem = slugify(source_name)[:40] or "pdf"
    digest = hashlib.sha1(source_url.encode("utf-8")).hexdigest()[:10]
    return f"{stem}-{digest}"


def resolve_source_url(req: SummarizeRequest) -> str:
    source_url = (req.source_url or req.url or "").strip()
    if not source_url:
        raise HTTPException(status_code=400, detail="Missing source_url")
    parsed = urlparse(source_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=400, detail="source_url must be a valid http(s) URL"
        )
    return source_url


def detect_original_filename(source_url: str) -> str:
    parsed = urlparse(source_url)
    candidate = Path(unquote(parsed.path)).name
    return sanitize_filename(candidate or "downloaded.pdf")


def format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


def format_time(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    if m > 0:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def shorten(text: str, width: int) -> str:
    text = " ".join((text or "").split())
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def build_status_link(task_id: str) -> str:
    return f"http://127.0.0.1:{SERVER_PORT}/status/{task_id}"


def normalize_relative_dir(relative_dir: str) -> str:
    normalized = (relative_dir or "").replace("\\", "/").strip().strip("/")
    parts = [part.strip() for part in normalized.split("/") if part.strip()]
    if len(parts) != 3:
        raise RuntimeError("final_relative_dir must contain exactly 3 levels")
    if any(part in {".", ".."} for part in parts):
        raise RuntimeError("final_relative_dir cannot contain '.' or '..'")
    return "/".join(parts)


def normalize_leaf_filename(filename: str, expected_suffix: str) -> str:
    text = (filename or "").strip()
    if not text:
        raise RuntimeError("Missing filename in task result manifest")
    if "/" in text or "\\" in text:
        raise RuntimeError("Manifest filenames must be leaf names, not paths")
    if expected_suffix and not text.lower().endswith(expected_suffix.lower()):
        raise RuntimeError(f"Expected filename ending with {expected_suffix}")
    return text


def task_public_view(task_id: str, info: dict) -> dict:
    st = agent_stats.get(task_id, {})
    return {
        "task_id": task_id,
        "status": info.get("status", "unknown"),
        "filename": info.get("filename", ""),
        "source_url": info.get("source_url", ""),
        "source_host": info.get("source_host", ""),
        "source_kind": info.get("source_kind", ""),
        "display_title": info.get("display_title", ""),
        "original_filename": info.get("original_filename", ""),
        "staging_pdf": info.get("staging_pdf", ""),
        "final_relative_dir": info.get("final_relative_dir", ""),
        "final_pdf_path": info.get("final_pdf_path", ""),
        "final_markdown_paths": info.get("final_markdown_paths", []),
        "error": info.get("error", ""),
        "status_url": build_status_link(task_id),
        "bytes_received": st.get("bytes", 0),
        "elapsed": time.time() - st.get("start_time", time.time()),
    }


def enable_windows_ansi():
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_ulong()
        kernel32.GetConsoleMode(handle, ctypes.byref(mode))
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


DOWNLOAD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/pdf,*/*",
}


async def download_pdf(url: str, save_path: Path) -> None:
    headers = dict(DOWNLOAD_HEADERS)
    headers["Referer"] = url

    async with httpx.AsyncClient(
        follow_redirects=True, timeout=120.0, headers=headers
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        content = resp.content
        content_type = resp.headers.get("content-type", "").lower()

    if not content.startswith(b"%PDF") and "pdf" not in content_type:
        raise RuntimeError(
            f"Downloaded content is not a PDF (content-type: {content_type or 'unknown'})"
        )

    save_path.write_bytes(content)


def build_agent_prompt(task_id: str, pdf_path: Path, task_result_path: Path) -> str:
    parts = [
        f"请帮我总结这篇论文 {pdf_path}。",
        f"这是一个来自浏览器直接 PDF 标签页的总结任务，论文库根目录是 {PAPER_DIR}。",
        "请根据论文内容决定最终的三级目录（一级/二级/三级）；优先复用现有目录，不合适再新建合适的三级目录。",
        "最终的 PDF、翻译版 Markdown、提炼版 Markdown 必须放在同一个最终目录中。",
        "如果当前 PDF 文件名不是论文真实标题，请先重命名为真实标题；Windows 非法字符按既有规则替换。",
        f"完成后请把一个 UTF-8 编码的 JSON 结果文件写到 {task_result_path}。",
        (
            "JSON 必须至少包含这些字段："
            " task_id, final_relative_dir, pdf_filename, translation_filename, summary_filename, markdown_files。"
        ),
        "final_relative_dir 必须是相对于论文库根目录的三级相对路径，不要写绝对路径。",
    ]
    return " ".join(parts)


def append_output_tail(task_id: str, chunk: bytes) -> None:
    stats = agent_stats.get(task_id)
    if not stats:
        return
    decoded = chunk.decode("utf-8", errors="replace")
    stats["output_tail"] = (stats.get("output_tail", "") + decoded)[-4000:]


async def read_stream(task_id: str, stream):
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        stats = agent_stats.get(task_id)
        if stats:
            stats["bytes"] += len(chunk)
            stats["last_active"] = time.time()
        append_output_tail(task_id, chunk)


async def wait_for_result_manifest(task_result_path: Path) -> dict:
    for _ in range(10):
        if task_result_path.exists():
            with open(task_result_path, encoding="utf-8") as f:
                return json.load(f)
        await asyncio.sleep(0.2)
    raise RuntimeError("Agent finished but did not write task_result.json")


def validate_task_result(task_result: dict) -> dict:
    final_relative_dir = normalize_relative_dir(
        str(task_result.get("final_relative_dir", ""))
    )
    pdf_filename = normalize_leaf_filename(
        str(task_result.get("pdf_filename", "")), ".pdf"
    )
    translation_filename = normalize_leaf_filename(
        str(task_result.get("translation_filename", "")), ".md"
    )
    summary_filename = normalize_leaf_filename(
        str(task_result.get("summary_filename", "")), ".md"
    )

    markdown_files = task_result.get("markdown_files") or [
        translation_filename,
        summary_filename,
    ]
    if not isinstance(markdown_files, list) or len(markdown_files) < 2:
        raise RuntimeError("markdown_files must be a list with at least 2 entries")
    markdown_files = [
        normalize_leaf_filename(str(item), ".md") for item in markdown_files
    ]

    final_pdf_path = Path(final_relative_dir) / pdf_filename
    final_markdown_paths = [
        str(Path(final_relative_dir) / item) for item in markdown_files
    ]

    expected_paths = [str(final_pdf_path), *final_markdown_paths]
    for rel_path in expected_paths:
        if not (PAPER_DIR / rel_path).exists():
            raise RuntimeError(f"Expected output file not found: {rel_path}")

    return {
        "final_relative_dir": final_relative_dir,
        "pdf_filename": pdf_filename,
        "translation_filename": translation_filename,
        "summary_filename": summary_filename,
        "markdown_files": markdown_files,
        "final_pdf_path": str(final_pdf_path),
        "final_markdown_paths": final_markdown_paths,
    }


async def run_agent_process(task_id: str, prompt: str) -> tuple[int, str]:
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

    stats = agent_stats.setdefault(task_id, {})
    stats["output_tail"] = ""
    stats["model_attempt"] = AGENT_MODEL or "default"

    env = dict(os.environ)
    if AGENT_PROXY:
        env["http_proxy"] = AGENT_PROXY
        env["https_proxy"] = AGENT_PROXY
        env["HTTP_PROXY"] = AGENT_PROXY
        env["HTTPS_PROXY"] = AGENT_PROXY

    if sys.platform == "win32":
        cmd_str = subprocess.list2cmdline(cmd_parts)
        process = await asyncio.create_subprocess_shell(
            cmd_str,
            cwd=str(CURSOR_WORKSPACE),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    else:
        process = await asyncio.create_subprocess_exec(
            *cmd_parts,
            cwd=str(CURSOR_WORKSPACE),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

    stdout_task = asyncio.create_task(read_stream(task_id, process.stdout))
    stderr_task = asyncio.create_task(read_stream(task_id, process.stderr))
    await process.wait()
    await asyncio.gather(stdout_task, stderr_task)
    return process.returncode, " ".join(stats.get("output_tail", "").split())


async def trigger_cursor_agent(
    task_id: str, pdf_path: Path, task_result_path: Path
) -> dict:
    if task_result_path.exists():
        task_result_path.unlink()

    prompt = build_agent_prompt(task_id, pdf_path, task_result_path)
    returncode, tail = await run_agent_process(task_id, prompt)

    if returncode != 0:
        if tail:
            raise RuntimeError(f"Agent exited with code {returncode}: {tail[-500:]}")
        raise RuntimeError(f"Agent exited with code {returncode}")

    task_result = await wait_for_result_manifest(task_result_path)

    agent_error = task_result.get("error") or ""
    agent_status = task_result.get("status", "")
    if agent_error or agent_status == "failed":
        raise RuntimeError(agent_error or "Agent reported failure in task_result.json")

    return validate_task_result(task_result)


def clear_dashboard_line():
    global _dash_prev_line_len
    if _dash_prev_line_len <= 0:
        return
    sys.stdout.write("\r" + (" " * _dash_prev_line_len) + "\r")
    sys.stdout.flush()
    _dash_prev_line_len = 0


def render_dashboard_line(line: str):
    global _dash_prev_line_len
    width = shutil.get_terminal_size((160, 20)).columns
    if width > 4 and len(line) >= width:
        line = line[: width - 1] + "…"
    padding = max(_dash_prev_line_len - len(line), 0)
    sys.stdout.write("\r" + line + (" " * padding))
    sys.stdout.flush()
    _dash_prev_line_len = len(line)


def build_task_segment(task_id: str, info: dict, tick: int) -> str:
    status = info["status"]
    st = agent_stats.get(task_id, {})
    start = st.get("start_time", time.time())
    elapsed = format_time(time.time() - start)
    host = shorten(info.get("source_host", "-"), 18)
    title = shorten(info.get("display_title") or info.get("filename", task_id), 28)

    if status == "downloading":
        spinner = SPINNER[tick % len(SPINNER)]
        return f"{spinner} {shorten(task_id, 18)} {host} {title} downloading {elapsed}"

    recv = format_size(st.get("bytes", 0))
    ago = time.time() - st.get("last_active", start)
    activity = "● active" if ago < 3 else f"○ {format_time(ago)} ago"
    spinner = SPINNER[tick % len(SPINNER)]
    return f"{spinner} {shorten(task_id, 18)} {host} {title} {recv} {activity}"


def build_terminal_event_line(task_id: str, info: dict) -> str:
    base = f"{info['status'].upper()} {shorten(task_id, 18)} {shorten(info.get('source_host', '-'), 18)}"
    if info["status"] == "completed":
        target = info.get("final_relative_dir") or info.get("filename", "")
        return f"✓ {base} -> {target} | {build_status_link(task_id)}"
    error = shorten(info.get("error", "FAILED"), 120)
    return f"✗ {base} {error} | {build_status_link(task_id)}"


async def dashboard():
    tick = 0
    while True:
        await asyncio.sleep(0.5)
        tick += 1

        if not tasks:
            continue

        active_segments = []
        finished_lines = []
        for task_id, info in list(tasks.items()):
            status = info["status"]
            if status in {"downloading", "running"}:
                active_segments.append(build_task_segment(task_id, info, tick))
            elif status in {"completed", "failed"} and not info.get(
                "_dashboard_announced"
            ):
                finished_lines.append(build_terminal_event_line(task_id, info))
                info["_dashboard_announced"] = True

        if finished_lines:
            clear_dashboard_line()
            for line in finished_lines:
                print(line)

        if active_segments:
            render_dashboard_line(" | ".join(active_segments))
        else:
            clear_dashboard_line()


@app.on_event("startup")
async def startup_event():
    asyncio.create_task(dashboard())


@app.post("/summarize")
async def summarize(req: SummarizeRequest):
    source_url = resolve_source_url(req)
    source_host = urlparse(source_url).netloc
    original_filename = detect_original_filename(source_url)
    task_id = build_task_id(source_url)
    display_title = (req.page_title or req.tab_title or original_filename).strip()

    if task_id in tasks and tasks[task_id]["status"] in ("downloading", "running"):
        raise HTTPException(
            status_code=409,
            detail=f"任务 {task_id} 已在处理中，请勿重复提交",
        )

    task_dir = STAGING_DIR / task_id
    if task_dir.exists():
        shutil.rmtree(task_dir)
    task_dir.mkdir(parents=True, exist_ok=True)

    staging_pdf = task_dir / original_filename
    task_result_path = task_dir / "task_result.json"

    now = time.time()
    agent_stats[task_id] = {"bytes": 0, "last_active": now, "start_time": now}
    tasks[task_id] = {
        "status": "downloading",
        "task_id": task_id,
        "filename": original_filename,
        "original_filename": original_filename,
        "source_url": source_url,
        "source_host": source_host,
        "source_kind": req.source_kind,
        "display_title": display_title,
        "staging_pdf": str(staging_pdf),
        "final_relative_dir": "",
        "final_pdf_path": "",
        "final_markdown_paths": [],
        "task_result_path": str(task_result_path),
        "error": "",
    }
    save_history_entry(
        task_id,
        status="downloading",
        filename=original_filename,
        original_filename=original_filename,
        source_url=source_url,
        source_host=source_host,
        source_kind=req.source_kind,
        display_title=display_title,
        staging_pdf=str(staging_pdf),
        final_relative_dir="",
        final_pdf_path="",
        final_markdown_paths=[],
        url=source_url,
    )

    try:
        await download_pdf(source_url, staging_pdf)
    except Exception as exc:
        tasks[task_id]["status"] = "failed"
        tasks[task_id]["error"] = str(exc)
        save_history_entry(task_id, status="failed", error=str(exc))
        raise HTTPException(status_code=500, detail=f"PDF download failed: {exc}")

    tasks[task_id]["status"] = "running"
    agent_stats[task_id]["last_active"] = time.time()
    save_history_entry(task_id, status="running")

    task = asyncio.create_task(
        trigger_cursor_agent(task_id, staging_pdf, task_result_path)
    )

    def on_done(done_task):
        try:
            result = done_task.result()
        except Exception as exc:
            tasks[task_id]["status"] = "failed"
            tasks[task_id]["error"] = str(exc)
            save_history_entry(task_id, status="failed", error=str(exc))
            return

        tasks[task_id]["status"] = "completed"
        tasks[task_id]["filename"] = result["pdf_filename"]
        tasks[task_id]["final_relative_dir"] = result["final_relative_dir"]
        tasks[task_id]["final_pdf_path"] = result["final_pdf_path"]
        tasks[task_id]["final_markdown_paths"] = result["final_markdown_paths"]
        save_history_entry(
            task_id,
            status="completed",
            filename=result["pdf_filename"],
            final_relative_dir=result["final_relative_dir"],
            final_pdf_path=result["final_pdf_path"],
            final_markdown_paths=result["final_markdown_paths"],
        )

    task.add_done_callback(on_done)

    response = task_public_view(task_id, tasks[task_id])
    response["message"] = "PDF downloaded. Cursor Agent is summarizing..."
    return response


@app.get("/status/{task_id}")
async def get_status(task_id: str):
    if task_id in tasks:
        return task_public_view(task_id, tasks[task_id])

    history = load_history()
    if task_id in history:
        entry = dict(history[task_id])
        entry.setdefault("task_id", task_id)
        entry.setdefault("status_url", build_status_link(task_id))
        return entry

    raise HTTPException(status_code=404, detail="Task not found")


@app.get("/history")
async def get_history():
    history = load_history()
    for task_id, entry in history.items():
        entry.setdefault("task_id", task_id)
        entry.setdefault("status_url", build_status_link(task_id))
    return history


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    enable_windows_ansi()
    print(f"Paper dir:    {PAPER_DIR}")
    print(f"Staging dir:  {STAGING_DIR}")
    print(f"Workspace:    {CURSOR_WORKSPACE}")
    print(f"Listening on  http://127.0.0.1:{SERVER_PORT}")
    print()
    uvicorn.run(app, host="127.0.0.1", port=SERVER_PORT, log_level="warning")
