import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlparse

from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from urllib.request import url2pathname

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
AGENT_TIMEOUT = int(config.get("agent_timeout", 1800))
STAGING_DIR = Path(config.get("staging_dir", str(DEFAULT_STAGING_DIR)))

PAPER_DIR.mkdir(parents=True, exist_ok=True)
STAGING_DIR.mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    asyncio.create_task(dashboard())
    yield


app = FastAPI(title="PDF Paper Summarizer", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

tasks: dict[str, dict] = {}
agent_stats: dict[str, dict] = {}
HISTORY_PATH = PAPER_DIR / "history.json"
_dash_prev_line_count = 0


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
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return source_url
    if parsed.scheme == "file" and (parsed.path or parsed.netloc):
        return source_url
    raise HTTPException(
        status_code=400,
        detail="source_url must be a valid http(s) URL or file:// URL",
    )


def file_url_to_path(source_url: str) -> Path:
    parsed = urlparse(source_url)
    if parsed.scheme != "file":
        raise RuntimeError("source_url is not a file:// URL")

    raw_path = parsed.path or ""
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        raw_path = f"//{parsed.netloc}{raw_path}"

    if sys.platform == "win32":
        local_path = Path(url2pathname(unquote(raw_path)))
    else:
        local_path = Path(unquote(raw_path))

    return local_path


def validate_local_pdf_path(local_path: Path) -> None:
    if not local_path.exists():
        raise RuntimeError(f"Local PDF not found: {local_path}")
    if not local_path.is_file():
        raise RuntimeError(f"Local PDF path is not a file: {local_path}")

    try:
        with open(local_path, "rb") as f:
            header = f.read(1024)
    except OSError as exc:
        raise RuntimeError(f"Failed to read local PDF: {exc}")

    if b"%PDF" not in header:
        raise RuntimeError(f"Local file is not a PDF: {local_path}")


def detect_original_filename(source_url: str) -> str:
    parsed = urlparse(source_url)
    candidate = Path(unquote(parsed.path)).name
    return sanitize_filename(candidate or "downloaded.pdf")


def extract_arxiv_id(url: str) -> str:
    m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?", url)
    return m.group(1) if m else ""


def build_title_key(text: str) -> str:
    normalized = unquote(text or "").strip()
    if not normalized:
        return ""
    lower = normalized.lower()
    if lower.endswith(".pdf") or lower.endswith(".md"):
        normalized = Path(normalized).stem
        lower = normalized.lower()
    if lower.endswith("_summary"):
        normalized = normalized[: -len("_summary")]
    normalized = normalized.translate(
        str.maketrans(
            {
                "：": ":",
                "？": "?",
                "＜": "<",
                "＞": ">",
                "｜": "|",
                "＊": "*",
                "“": '"',
                "”": '"',
            }
        )
    )
    return slugify(normalized)


def find_existing_triplet(candidate_names: list[str]) -> dict | None:
    candidate_keys = {
        build_title_key(name) for name in candidate_names if build_title_key(name)
    }
    if not candidate_keys:
        return None

    for pdf_path in PAPER_DIR.rglob("*.pdf"):
        pdf_key = build_title_key(pdf_path.stem)
        if pdf_key not in candidate_keys:
            continue

        translation_path = pdf_path.with_suffix(".md")
        summary_path = pdf_path.with_name(f"{pdf_path.stem}_summary.md")
        if not (translation_path.exists() and summary_path.exists()):
            continue

        rel_dir = str(pdf_path.parent.relative_to(PAPER_DIR)).replace("\\", "/")
        final_pdf_path = str(Path(rel_dir) / pdf_path.name).replace("\\", "/")
        return {
            "filename": pdf_path.name,
            "final_relative_dir": rel_dir,
            "final_pdf_path": final_pdf_path,
            "final_markdown_paths": [
                str(Path(rel_dir) / translation_path.name).replace("\\", "/"),
                str(Path(rel_dir) / summary_path.name).replace("\\", "/"),
            ],
        }

    return None


async def fetch_arxiv_title(arxiv_id: str) -> str:
    if not arxiv_id:
        return ""
    api_url = f"https://export.arxiv.org/api/query?id_list={arxiv_id}"
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=10.0) as client:
            resp = await client.get(api_url)
            resp.raise_for_status()
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = ET.fromstring(resp.text).find("atom:entry", ns)
        if entry is not None:
            title_el = entry.find("atom:title", ns)
            if title_el is not None and title_el.text:
                return " ".join(title_el.text.split())
    except Exception:
        pass
    return ""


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
        "output_tail": st.get("output_tail", ""),
        "log_path": st.get("log_path", ""),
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


def copy_local_pdf(source_url: str, save_path: Path) -> None:
    local_path = file_url_to_path(source_url)
    validate_local_pdf_path(local_path)
    shutil.copy2(local_path, save_path)


async def stage_pdf_source(source_url: str, save_path: Path) -> None:
    parsed = urlparse(source_url)
    if parsed.scheme == "file":
        await asyncio.to_thread(copy_local_pdf, source_url, save_path)
        return
    await download_pdf(source_url, save_path)


def build_agent_prompt(task_id: str, pdf_path: Path, task_result_path: Path) -> str:
    parts = [
        f"请总结论文 {pdf_path}，论文库根目录 {PAPER_DIR}，"
        f"结果清单写到 {task_result_path}（task_id 填 {task_id}）。",
        f"决定目录时逐级 ls {PAPER_DIR}，优先复用现有目录。",
        "不要列计划，直接按 SKILL 步骤执行。",
    ]
    return " ".join(parts)


def append_output_tail(task_id: str, chunk: bytes) -> None:
    stats = agent_stats.get(task_id)
    if not stats:
        return
    decoded = chunk.decode("utf-8", errors="replace")
    stats["output_tail"] = (stats.get("output_tail", "") + decoded)[-4000:]
    log_path = stats.get("log_path")
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(decoded)
        except OSError:
            pass


async def read_stream(task_id: str, stream):
    buf = b""
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        stats = agent_stats.get(task_id)
        if stats:
            stats["bytes"] += len(chunk)
            stats["last_active"] = time.time()
        append_output_tail(task_id, chunk)
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                sid = obj.get("session_id", "")
                if sid and stats and not stats.get("chat_id"):
                    stats["chat_id"] = sid
            except (json.JSONDecodeError, AttributeError):
                pass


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
    stats = agent_stats.setdefault(task_id, {})
    stats["output_tail"] = ""
    stats["model_attempt"] = AGENT_MODEL or "default"

    cmd_parts = [
        AGENT_CMD,
        "-p",
        "--force",
        "--trust",
        "--output-format",
        "stream-json",
        "--workspace",
        str(CURSOR_WORKSPACE),
    ]
    if AGENT_MODEL:
        cmd_parts += ["--model", AGENT_MODEL]
    cmd_parts.append(prompt)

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

    timed_out = False
    try:
        await asyncio.wait_for(process.wait(), timeout=AGENT_TIMEOUT)
    except asyncio.TimeoutError:
        timed_out = True
        try:
            process.kill()
        except OSError:
            pass
        await process.wait()

    await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)

    if timed_out:
        raise RuntimeError(
            f"Agent process timed out after {format_time(AGENT_TIMEOUT)}"
        )
    return process.returncode, " ".join(stats.get("output_tail", "").split())


async def trigger_cursor_agent(
    task_id: str, pdf_path: Path, task_result_path: Path
) -> dict:
    if task_result_path.exists():
        task_result_path.unlink()

    prompt = build_agent_prompt(task_id, pdf_path, task_result_path)

    process_error: str | None = None
    try:
        returncode, tail = await run_agent_process(task_id, prompt)
        if returncode != 0:
            process_error = (
                f"Agent exited with code {returncode}: {tail[-500:]}"
                if tail
                else f"Agent exited with code {returncode}"
            )
    except RuntimeError as exc:
        process_error = str(exc)

    task_result = None
    for _ in range(15):
        if task_result_path.exists():
            try:
                with open(task_result_path, encoding="utf-8") as f:
                    task_result = json.load(f)
                break
            except Exception:
                pass
        await asyncio.sleep(0.5)

    if task_result:
        agent_error = task_result.get("error") or ""
        agent_status = task_result.get("status", "")
        if agent_error or agent_status == "failed":
            raise RuntimeError(
                agent_error or "Agent reported failure in task_result.json"
            )
        return validate_task_result(task_result)

    raise RuntimeError(
        process_error or "Agent finished but did not write task_result.json"
    )


def clear_dashboard():
    global _dash_prev_line_count
    if _dash_prev_line_count <= 0:
        return
    if _dash_prev_line_count > 1:
        sys.stdout.write(f"\033[{_dash_prev_line_count - 1}A")
    sys.stdout.write("\r\033[J")
    sys.stdout.flush()
    _dash_prev_line_count = 0


def render_dashboard(lines: list[str]):
    global _dash_prev_line_count
    if not lines:
        clear_dashboard()
        return
    width = shutil.get_terminal_size((160, 20)).columns
    if _dash_prev_line_count > 1:
        sys.stdout.write(f"\033[{_dash_prev_line_count - 1}A")
    sys.stdout.write("\r")
    for i, line in enumerate(lines):
        if width > 4 and len(line) >= width:
            line = line[: width - 1] + "…"
        sys.stdout.write(line + "\033[K")
        if i < len(lines) - 1:
            sys.stdout.write("\n")
    extra = max(_dash_prev_line_count - len(lines), 0)
    for _ in range(extra):
        sys.stdout.write("\n\033[K")
    if extra > 0:
        sys.stdout.write(f"\033[{extra}A")
    sys.stdout.flush()
    _dash_prev_line_count = len(lines)


def build_resume_command(session_id: str) -> str:
    if not session_id:
        return "cmd: (waiting for session_id...)"
    return f'cmd: agent --resume={session_id} --workspace "{CURSOR_WORKSPACE}"'


def build_watch_command(task_id: str) -> str:
    return f'watch: irm "{build_status_link(task_id)}" | ConvertTo-Json -Depth 6'


def build_task_segment(task_id: str, info: dict, tick: int) -> list[str]:
    status = info["status"]
    st = agent_stats.get(task_id, {})
    start = st.get("start_time", time.time())
    elapsed = format_time(time.time() - start)
    title = shorten(info.get("display_title") or info.get("filename", task_id), 48)
    source_id = extract_arxiv_id(info.get("source_url", "")) or task_id
    spinner = SPINNER[tick % len(SPINNER)]
    link = build_status_link(task_id)
    session_id = st.get("chat_id", "")
    command = build_resume_command(session_id)
    watch_command = build_watch_command(task_id)

    if status == "downloading":
        return [
            f" {spinner} id:{source_id} {title}",
            f"   status:downloading elapsed:{elapsed} {link}",
            f"   {command}",
            f"   {watch_command}",
        ]

    recv = format_size(st.get("bytes", 0))
    ago = time.time() - st.get("last_active", start)
    dot = "●" if ago < 3 else "○"
    activity = "active" if ago < 3 else "idle"
    return [
        f" {spinner} id:{source_id} {title}",
        f"   status:{status} {dot}{activity} recv:{recv} elapsed:{elapsed} {link}",
        f"   {command}",
        f"   {watch_command}",
    ]


def build_terminal_event_line(task_id: str, info: dict) -> str:
    title = shorten(info.get("display_title") or info.get("filename", task_id), 36)
    link = build_status_link(info.get("task_id", ""))
    if info["status"] == "completed":
        target = info.get("final_relative_dir") or info.get("filename", "")
        return f"  ✓ {title}  ->  {target}  {link}"
    if info["status"] == "skipped":
        target = info.get("final_relative_dir") or ""
        return f"  ⬡ {title}  已翻译  {target}"
    error = shorten(info.get("error", "FAILED"), 80)
    return f"  ✗ {title}  {error}  {link}"


async def dashboard():
    tick = 0
    while True:
        await asyncio.sleep(0.5)
        tick += 1

        if not tasks:
            continue

        active_lines = []
        finished_lines = []
        for task_id, info in list(tasks.items()):
            status = info["status"]
            if status in {"downloading", "running"}:
                active_lines.extend(build_task_segment(task_id, info, tick))
            elif status in {"completed", "failed", "skipped"} and not info.get(
                "_dashboard_announced"
            ):
                finished_lines.append(build_terminal_event_line(task_id, info))
                info["_dashboard_announced"] = True

        if finished_lines:
            clear_dashboard()
            for line in finished_lines:
                print(line)

        if active_lines:
            render_dashboard(active_lines)
        else:
            clear_dashboard()


@app.post("/summarize")
async def summarize(req: SummarizeRequest):
    source_url = resolve_source_url(req)
    parsed_source = urlparse(source_url)
    source_host = parsed_source.netloc or (
        "local" if parsed_source.scheme == "file" else ""
    )
    original_filename = detect_original_filename(source_url)
    task_id = build_task_id(source_url)
    display_title = (req.page_title or req.tab_title or original_filename).strip()

    arxiv_id = extract_arxiv_id(source_url)
    if arxiv_id and len(display_title) < 25:
        fetched = await fetch_arxiv_title(arxiv_id)
        if fetched:
            display_title = fetched

    if task_id in tasks and tasks[task_id]["status"] in ("downloading", "running"):
        raise HTTPException(
            status_code=409,
            detail=f"任务 {task_id} 已在处理中，请勿重复提交",
        )

    history = load_history()
    existing = history.get(task_id)
    if not existing and arxiv_id:
        for entry in history.values():
            entry_url = entry.get("source_url") or entry.get("url", "")
            if extract_arxiv_id(entry_url) == arxiv_id:
                existing = entry
                break
    if existing and existing.get("status") == "completed":
        final_dir = existing.get("final_relative_dir", "")
        pdf_name = existing.get("filename", "")
        tasks[task_id] = {
            "status": "skipped",
            "task_id": task_id,
            "filename": pdf_name,
            "original_filename": original_filename,
            "source_url": source_url,
            "source_host": source_host,
            "source_kind": req.source_kind,
            "display_title": display_title,
            "final_relative_dir": final_dir,
            "final_pdf_path": existing.get("final_pdf_path", ""),
            "final_markdown_paths": existing.get("final_markdown_paths", []),
            "error": "",
        }
        raise HTTPException(
            status_code=409,
            detail=f"该论文已翻译完成，位于 {final_dir}/{pdf_name}",
        )

    existing_triplet = find_existing_triplet(
        [display_title, original_filename, Path(original_filename).stem]
    )
    if existing_triplet:
        final_dir = existing_triplet["final_relative_dir"]
        pdf_name = existing_triplet["filename"]
        tasks[task_id] = {
            "status": "skipped",
            "task_id": task_id,
            "filename": pdf_name,
            "original_filename": original_filename,
            "source_url": source_url,
            "source_host": source_host,
            "source_kind": req.source_kind,
            "display_title": display_title,
            "final_relative_dir": final_dir,
            "final_pdf_path": existing_triplet["final_pdf_path"],
            "final_markdown_paths": existing_triplet["final_markdown_paths"],
            "error": "",
        }
        raise HTTPException(
            status_code=409,
            detail=f"该论文已翻译完成，位于 {final_dir}/{pdf_name}",
        )

    task_dir = STAGING_DIR / task_id
    if task_dir.exists():
        shutil.rmtree(task_dir)
    task_dir.mkdir(parents=True, exist_ok=True)

    staging_pdf = task_dir / original_filename
    task_result_path = task_dir / "task_result.json"

    log_path = str(task_dir / "agent_output.log")
    now = time.time()
    agent_stats[task_id] = {
        "bytes": 0,
        "last_active": now,
        "start_time": now,
        "log_path": log_path,
    }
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
        await stage_pdf_source(source_url, staging_pdf)
    except Exception as exc:
        tasks[task_id]["status"] = "failed"
        tasks[task_id]["error"] = str(exc)
        save_history_entry(task_id, status="failed", error=str(exc))
        raise HTTPException(status_code=500, detail=f"PDF staging failed: {exc}")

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


@app.post("/retry/{task_id}")
async def retry_task(task_id: str):
    task_dir = STAGING_DIR / task_id
    task_result_path = task_dir / "task_result.json"

    if not task_dir.exists():
        raise HTTPException(
            status_code=404, detail=f"Task directory not found: {task_dir}"
        )

    if not task_result_path.exists():
        raise HTTPException(
            status_code=404,
            detail="task_result.json not found — agent may not have finished writing it",
        )

    try:
        with open(task_result_path, encoding="utf-8") as f:
            task_result = json.load(f)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Failed to parse task_result.json: {exc}"
        )

    agent_error = task_result.get("error") or ""
    agent_status = task_result.get("status", "")
    if agent_error or agent_status == "failed":
        msg = agent_error or "Agent reported failure in task_result.json"
        if task_id in tasks:
            tasks[task_id]["status"] = "failed"
            tasks[task_id]["error"] = msg
        save_history_entry(task_id, status="failed", error=msg)
        raise HTTPException(status_code=500, detail=msg)

    try:
        result = validate_task_result(task_result)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Validation failed: {exc}")

    if task_id in tasks:
        tasks[task_id]["status"] = "completed"
        tasks[task_id]["filename"] = result["pdf_filename"]
        tasks[task_id]["final_relative_dir"] = result["final_relative_dir"]
        tasks[task_id]["final_pdf_path"] = result["final_pdf_path"]
        tasks[task_id]["final_markdown_paths"] = result["final_markdown_paths"]
        tasks[task_id].pop("_dashboard_announced", None)
    save_history_entry(
        task_id,
        status="completed",
        filename=result["pdf_filename"],
        final_relative_dir=result["final_relative_dir"],
        final_pdf_path=result["final_pdf_path"],
        final_markdown_paths=result["final_markdown_paths"],
    )
    return {
        "message": "Task recovered successfully",
        "task_id": task_id,
        **result,
    }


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
