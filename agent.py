import argparse
import base64
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright
import requests

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

GA6_URL = os.getenv("GA6_URL", "https://exam.sanand.workers.dev/tds-2026-09-ga6")
GITHUB_OWNER = os.getenv("GITHUB_OWNER", "24f2004622")
GITHUB_REPO = os.getenv("GITHUB_REPO", "my-work")
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main")
GITHUB_SUBDIR = os.getenv("GITHUB_SUBDIR", "ga6-chart")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GA6_STORAGE_STATE_B64 = os.getenv("GA6_STORAGE_STATE_B64", "")
PORT = int(os.getenv("PORT", "8080"))
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "15"))
RELOAD_EVERY_POLLS = int(os.getenv("RELOAD_EVERY_POLLS", "120"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
AIPIPE_TOKEN = os.getenv("AIPIPE_TOKEN", "").strip()
AIPIPE_MODEL = os.getenv("AIPIPE_MODEL", "gpt-4.1").strip()
AIPIPE_BASE_URL = os.getenv("AIPIPE_BASE_URL", "https://aipipe.org/openai/v1").strip().rstrip("/")
MAX_SOLVER_STEPS = int(os.getenv("MAX_SOLVER_STEPS", "15"))

HEALTH_STATE = {"status": "starting", "polls": 0, "best_score": None, "last_status": ""}

PROFILE_DIR = BASE_DIR / "browser_profile"
REPO_DIR = BASE_DIR / "repo"
ARTIFACTS_DIR = BASE_DIR / "artifacts"
LOG_FILE = BASE_DIR / "ga6_agent.log"

QUESTION_CARD_SELECTOR = "#hq-night-chart-server"
STATUS_SELECTOR = "#q-night-chart-server-status"
CONTROLS_SELECTOR = "#q-night-chart-server-controls"
INPUT_SELECTOR = "#q-night-chart-server"
FEEDBACK_SELECTOR = "#q-night-chart-server-feedback"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
log = logging.getLogger("ga6-chart-agent")


def prevent_windows_sleep() -> None:
    """Keep Windows awake (screen may turn off) while the daemon runs."""
    if os.name == "nt":
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        )
        log.info("Windows sleep prevention enabled (ES_CONTINUOUS | ES_SYSTEM_REQUIRED).")


def restore_windows_sleep() -> None:
    if os.name == "nt":
        ES_CONTINUOUS = 0x80000000
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


def start_health_server() -> None:
    """Expose a lightweight /health endpoint for cloud hosts (Render/Fly/Railway)."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(HEALTH_STATE).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = HTTPServer(("0.0.0.0", PORT), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    log.info("Health server listening on port %d (/health)", PORT)


def ensure_repo_ready() -> None:
    """Clone the target GitHub repo if missing and configure git auth/identity."""
    if GITHUB_TOKEN:
        remote_url = f"https://x-access-token:{GITHUB_TOKEN}@github.com/{GITHUB_OWNER}/{GITHUB_REPO}.git"
    else:
        remote_url = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.git"

    if not (REPO_DIR / ".git").exists():
        log.info("Cloning %s/%s into %s...", GITHUB_OWNER, GITHUB_REPO, REPO_DIR)
        subprocess.run(["git", "clone", remote_url, str(REPO_DIR)], check=True)
    elif GITHUB_TOKEN:
        subprocess.run(["git", "remote", "set-url", "origin", remote_url], cwd=str(REPO_DIR), check=True)

    subprocess.run(["git", "config", "user.name", GITHUB_OWNER], cwd=str(REPO_DIR), check=True)
    subprocess.run(
        ["git", "config", "user.email", f"{GITHUB_OWNER}@users.noreply.github.com"],
        cwd=str(REPO_DIR),
        check=True,
    )


def is_logged_in(page) -> bool:
    """Return True if the GA6 question card is present in the DOM."""
    return page.locator(QUESTION_CARD_SELECTOR).count() > 0


def get_question_state(page) -> dict:
    """Read the exact state of #hq-night-chart-server."""
    return page.evaluate(
        """() => {
            const card = document.querySelector('#hq-night-chart-server');
            if (!card) return { found: false };

            const statusEl = document.querySelector('#q-night-chart-server-status');
            const controlsEl = document.querySelector('#q-night-chart-server-controls');
            const feedbackEl = document.querySelector('#q-night-chart-server-feedback');
            const historyEl = document.querySelector('#q-night-chart-server-history');
            const chartLinkEl = controlsEl ? controlsEl.querySelector('a[href]') : null;

            const statusText = statusEl ? statusEl.textContent.trim() : '';
            const feedbackText = feedbackEl ? feedbackEl.textContent.trim() : '';
            const historyText = historyEl ? historyEl.textContent.trim() : '';
            const controlsHidden = controlsEl ? controlsEl.hasAttribute('hidden') : true;
            const hasNoChart = statusText.includes('No chart currently available');

            const scoreMatch = statusText.match(/Best score:\\s*([0-9.]+)/i);
            const bestScore = scoreMatch ? parseFloat(scoreMatch[1]) : null;

            return {
                found: true,
                statusText,
                feedbackText,
                historyText,
                controlsHidden,
                hasNoChart,
                isOpen: !controlsHidden || !hasNoChart,
                bestScore,
                chartUrl: chartLinkEl ? chartLinkEl.href : '',
                cardText: card.innerText || '',
                controlsHtml: controlsEl ? controlsEl.innerHTML : '',
            };
        }"""
    )


def capture_chart_artifacts(chart_page, run_dir: Path) -> tuple[list[Path], str]:
    """Capture screenshots, canvas/img/svg elements, and DOM/script text from the opened chart page."""
    run_dir.mkdir(parents=True, exist_ok=True)
    image_paths: list[Path] = []

    full_path = run_dir / "chart_page_full.png"
    chart_page.screenshot(path=str(full_path), full_page=True)
    image_paths.append(full_path)

    canvases = chart_page.locator("canvas")
    for idx in range(canvases.count()):
        try:
            data_url = canvases.nth(idx).evaluate("el => el.toDataURL('image/png')")
            if data_url and "," in data_url:
                raw = base64.b64decode(data_url.split(",", 1)[1])
                c_path = run_dir / f"chart_canvas_{idx}.png"
                c_path.write_bytes(raw)
                image_paths.append(c_path)
        except Exception as exc:
            log.warning("Could not export canvas %d: %s", idx, exc)

    svgs = chart_page.locator("svg")
    for idx in range(svgs.count()):
        try:
            svg_html = svgs.nth(idx).evaluate("el => el.outerHTML")
            (run_dir / f"chart_svg_{idx}.svg").write_text(svg_html, encoding="utf-8")
            if svgs.nth(idx).is_visible():
                s_path = run_dir / f"chart_svg_{idx}.png"
                svgs.nth(idx).screenshot(path=str(s_path))
                image_paths.append(s_path)
        except Exception as exc:
            log.warning("Could not capture svg %d: %s", idx, exc)

    dom_snapshot = chart_page.evaluate(
        """() => {
            const title = document.title || '';
            const text = document.body ? document.body.innerText : '';
            const html = document.body ? document.body.innerHTML : '';
            return `TITLE: ${title}\\n\\nVISIBLE TEXT:\\n${text}\\n\\nHTML (first 20000 chars):\\n${html.slice(0, 20000)}`;
        }"""
    )
    (run_dir / "chart_dom.txt").write_text(dom_snapshot, encoding="utf-8")
    return image_paths, dom_snapshot


def safe_repo_path(rel_path: str) -> Path:
    """Resolve rel_path inside REPO_DIR, preventing directory traversal."""
    cleaned = rel_path.lstrip("/\\")
    target = (REPO_DIR / cleaned).resolve()
    if not str(target).startswith(str(REPO_DIR.resolve())):
        raise ValueError(f"Path escapes repo directory: {rel_path}")
    return target


def build_solver_tools(ga6_page, chart_page, run_dir: Path):
    """Create the tool functions exposed to Gemini during solving."""

    def inspect_chart_js(js_expression: str) -> str:
        """Evaluate a JavaScript function/expression on the open chart page (e.g. to read Chart.js/ECharts/Plotly/SVG data or hover tooltips) and return JSON."""
        log.info("Tool inspect_chart_js (%d chars)", len(js_expression))
        try:
            result = chart_page.evaluate(
                f"""() => {{
                    const res = ({js_expression});
                    return typeof res === 'string' ? res : JSON.stringify(res, null, 2);
                }}"""
            )
            return str(result)[:15000]
        except Exception as exc:
            return f"JS Error: {exc}"

    def hover_chart_and_read(x: float, y: float) -> str:
        """Move the mouse to (x, y) on the chart page to trigger interactive tooltips, then return visible body text."""
        chart_page.mouse.move(x, y)
        chart_page.wait_for_timeout(300)
        return chart_page.evaluate("() => document.body.innerText")[:8000]

    def write_repo_file(rel_path: str, content: str) -> str:
        """Write a UTF-8 text file inside the local GitHub repository clone (e.g. 'ga6-chart/report.json')."""
        target = safe_repo_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        log.info("Tool write_repo_file: %s (%d bytes)", rel_path, len(content))
        return f"Wrote {rel_path} ({len(content)} chars)."

    def read_repo_file(rel_path: str) -> str:
        """Read a UTF-8 text file from the local GitHub repository clone."""
        target = safe_repo_path(rel_path)
        if not target.exists():
            return f"File not found: {rel_path}"
        return target.read_text(encoding="utf-8")[:20000]

    def run_python(code: str) -> str:
        """Execute a Python snippet inside the repo subdirectory (e.g. to verify JSON/calculations)."""
        workdir = REPO_DIR / GITHUB_SUBDIR
        workdir.mkdir(parents=True, exist_ok=True)
        script_path = run_dir / "_tmp_solve.py"
        script_path.write_text(code, encoding="utf-8")
        log.info("Tool run_python executing in %s", workdir)
        proc = subprocess.run(
            [sys.executable, str(script_path)],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=60,
        )
        out = (proc.stdout or "") + ("\nSTDERR:\n" + proc.stderr if proc.stderr else "")
        return f"exit_code={proc.returncode}\n{out[:8000]}"

    def publish_to_github(commit_message: str) -> str:
        """Stage all changes in the repo, commit, push to GitHub origin, and return exact commit SHA and permalinks."""
        log.info("Tool publish_to_github: %s", commit_message)
        subprocess.run(["git", "add", "-A"], cwd=str(REPO_DIR), check=True)
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if status:
            subprocess.run(
                ["git", "commit", "-m", commit_message],
                cwd=str(REPO_DIR),
                check=True,
            )
            subprocess.run(
                ["git", "push", "origin", GITHUB_BRANCH],
                cwd=str(REPO_DIR),
                check=True,
            )
        commit_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

        changed_files = [
            str(p.relative_to(REPO_DIR)).replace("\\", "/")
            for p in (REPO_DIR / GITHUB_SUBDIR).rglob("*")
            if p.is_file()
        ] if (REPO_DIR / GITHUB_SUBDIR).exists() else []
        commit_blob_urls = [
            f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/blob/{commit_sha}/{f}"
            for f in changed_files
        ]
        return (
            f"Pushed commit {commit_sha} to https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.\n"
            f"Files in {GITHUB_SUBDIR}: {changed_files}\n"
            f"Commit permalinks (use the report.json permalink for submission):\n"
            + "\n".join(commit_blob_urls)
        )

    def submit_ga6_answer(permalink_url: str) -> str:
        """Fill #q-night-chart-server with the GitHub commit permalink, click 'Submit and grade', and return status + feedback."""
        log.info("Tool submit_ga6_answer: %s", permalink_url)
        inp = ga6_page.locator(INPUT_SELECTOR)
        inp.fill(permalink_url)
        btn = ga6_page.locator(f"{CONTROLS_SELECTOR} button:has-text('Submit and grade')").first
        btn.click()
        ga6_page.wait_for_timeout(5000)
        ga6_page.locator(QUESTION_CARD_SELECTOR).screenshot(path=str(run_dir / "after_submit.png"))
        state = get_question_state(ga6_page)
        return (
            f"Status: {state.get('statusText', '')}\n"
            f"Feedback: {state.get('feedbackText', '')}\n"
            f"History: {state.get('historyText', '')}"
        )

    return [
        inspect_chart_js,
        hover_chart_and_read,
        write_repo_file,
        read_repo_file,
        run_python,
        publish_to_github,
        submit_ga6_answer,
    ]


def _solve_with_aipipe(ga6_page, state: dict, dom_snapshot: str, image_paths: list[Path], tools: list) -> float | None:
    """Solve using AI Pipe OpenAI-compatible vision + tool-calling endpoint."""
    tool_map = {fn.__name__: fn for fn in tools}
    openai_tools = [
        {
            "type": "function",
            "function": {
                "name": fn.__name__,
                "description": (fn.__doc__ or "").strip(),
                "parameters": {
                    "type": "object",
                    "properties": {
                        k: {"type": "string"}
                        for k in fn.__code__.co_varnames[: fn.__code__.co_argcount]
                    },
                    "required": list(fn.__code__.co_varnames[: fn.__code__.co_argcount]),
                },
            },
        }
        for fn in tools
    ]
    # hover_chart_and_read takes floats (x, y)
    for t in openai_tools:
        if t["function"]["name"] == "hover_chart_and_read":
            t["function"]["parameters"]["properties"] = {"x": {"type": "number"}, "y": {"type": "number"}}

    system_instruction = (
        "You are an autonomous TDS GA6 solver agent. 'The chart without a CSV' just opened.\n"
        f"You have a local git clone of public GitHub repo https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.\n"
        f"Put all files for this submission in '{GITHUB_SUBDIR}/' (specifically '{GITHUB_SUBDIR}/report.json', "
        f"'{GITHUB_SUBDIR}/README.md', and '{GITHUB_SUBDIR}/extract.txt').\n\n"
        "CRITICAL RULES:\n"
        "1. Inspect the chart page carefully using the attached screenshots, DOM snapshot, and inspect_chart_js / hover_chart_and_read tools to extract the EXACT whole-dollar revenue values for EVERY date code and the EXACT assignment ID.\n"
        "2. Never publish sign-in links, quizSign tokens, or student emails in any file!\n"
        "3. Write report.json, README.md, and extract.txt in the same commit via write_repo_file.\n"
        "4. Call publish_to_github to commit and push. It returns a commit SHA permalink.\n"
        "5. Call submit_ga6_answer with that exact commit permalink (NOT a branch URL).\n"
        "6. Check Status/Feedback. If Best score < 1, fix, re-publish, and re-submit."
    )

    user_content: list[dict] = [
        {
            "type": "text",
            "text": (
                f"GA6 Question Instructions:\n{state.get('cardText', '')}\n\n"
                f"Chart Page DOM Snapshot:\n{dom_snapshot[:18000]}\n\n"
                "Extract the exact chart data, publish report.json + README.md + extract.txt to GitHub, "
                "and submit the commit permalink on GA6."
            ),
        }
    ]
    for p in image_paths:
        if p.exists():
            b64_img = base64.b64encode(p.read_bytes()).decode("ascii")
            user_content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_img}"}})

    messages: list[dict] = [
        {"role": "system", "content": system_instruction},
        {"role": "user", "content": user_content},
    ]

    for step in range(MAX_SOLVER_STEPS):
        resp = requests.post(
            f"{AIPIPE_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {AIPIPE_TOKEN}", "Content-Type": "application/json"},
            json={"model": AIPIPE_MODEL, "messages": messages, "tools": openai_tools, "temperature": 0.1},
            timeout=90,
        )
        resp.raise_for_status()
        msg = resp.json()["choices"][0]["message"]
        messages.append(msg)
        if msg.get("content"):
            log.info("AI Pipe step %d: %s", step + 1, msg["content"].strip()[:500])

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            latest = get_question_state(ga6_page)
            if latest.get("bestScore") is not None and latest["bestScore"] >= 1.0:
                return latest["bestScore"]
            if step < 2 and (latest.get("bestScore") or 0) < 1.0:
                messages.append({"role": "user", "content": f"Current GA6 status: {latest.get('statusText', '')}. Fix and retry."})
                continue
            break

        for tc in tool_calls:
            fn_name = tc["function"]["name"]
            fn_args = json.loads(tc["function"].get("arguments") or "{}")
            fn = tool_map.get(fn_name)
            out = str(fn(**fn_args)) if fn else f"Unknown tool: {fn_name}"
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": out})

        latest = get_question_state(ga6_page)
        if latest.get("bestScore") is not None and latest["bestScore"] >= 1.0:
            log.info("SUCCESS! Achieved Best score: %s", latest["bestScore"])
            return latest["bestScore"]

    return get_question_state(ga6_page).get("bestScore")


def solve_and_submit(ctx, ga6_page, state: dict) -> float | None:
    """Open the chart URL, capture artifacts, and run the AI solver loop to solve and submit."""
    if not GEMINI_API_KEY and not AIPIPE_TOKEN:
        log.error("Neither GEMINI_API_KEY nor AIPIPE_TOKEN is configured; cannot solve.")
        return None

    chart_url = state.get("chartUrl")
    if not chart_url:
        log.error("No chartUrl found in #q-night-chart-server-controls!")
        return None

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = ARTIFACTS_DIR / f"open_{stamp}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log.info("Opening chart URL in new tab: %s", chart_url)

    chart_page = ctx.new_page()
    try:
        chart_page.goto(chart_url, wait_until="networkidle", timeout=30000)
        chart_page.wait_for_timeout(3000)
        image_paths, dom_snapshot = capture_chart_artifacts(chart_page, run_dir)
        log.info("Captured %d chart artifacts in %s", len(image_paths), run_dir)

        tools = build_solver_tools(ga6_page, chart_page, run_dir)

        if AIPIPE_TOKEN:
            try:
                return _solve_with_aipipe(ga6_page, state, dom_snapshot, image_paths, tools)
            except Exception as exc:
                if not GEMINI_API_KEY:
                    raise
                log.warning("AI Pipe solver failed (%s); falling back to Gemini.", exc)

        client = genai.Client(api_key=GEMINI_API_KEY)

        system_instruction = (
            "You are an autonomous TDS GA6 solver agent. 'The chart without a CSV' just opened.\n"
            f"You have a local git clone of public GitHub repo https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.\n"
            f"Put all files for this submission in '{GITHUB_SUBDIR}/' (specifically '{GITHUB_SUBDIR}/report.json', "
            f"'{GITHUB_SUBDIR}/README.md', and '{GITHUB_SUBDIR}/extract.txt').\n\n"
            "CRITICAL RULES:\n"
            "1. Inspect the chart page carefully using the attached screenshots, DOM snapshot, and inspect_chart_js / hover_chart_and_read tools to extract the EXACT whole-dollar revenue values for EVERY date code and the EXACT assignment ID.\n"
            "2. Never publish sign-in links, quizSign tokens, or student emails in any file!\n"
            "3. Write report.json, README.md, and extract.txt (containing the reproducible extraction script/instructions) in the same commit via write_repo_file.\n"
            "4. Call publish_to_github to commit and push. It returns a commit SHA permalink like:\n"
            f"   https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/blob/<COMMIT_SHA>/{GITHUB_SUBDIR}/report.json\n"
            "5. Call submit_ga6_answer with that exact commit permalink (NOT a branch URL).\n"
            "6. Check the returned Status and Feedback. If Best score < 1, fix the issue, re-publish, and re-submit."
        )

        parts: list = [
            types.Part.from_text(
                text=(
                    f"GA6 Question Instructions:\n{state.get('cardText', '')}\n\n"
                    f"Chart Page DOM Snapshot:\n{dom_snapshot[:18000]}\n\n"
                    "Extract the exact chart data, publish report.json + README.md + extract.txt to GitHub, "
                    "and submit the commit permalink on GA6."
                )
            )
        ]
        for p in image_paths:
            if p.exists():
                parts.append(types.Part.from_bytes(data=p.read_bytes(), mime_type="image/png"))

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=tools,
            temperature=0.1,
        )

        chat = client.chats.create(model=GEMINI_MODEL, config=config)
        response = chat.send_message(parts)

        for step in range(MAX_SOLVER_STEPS):
            if response.text:
                log.info("Gemini step %d: %s", step + 1, response.text.strip()[:500])
            latest = get_question_state(ga6_page)
            if latest.get("bestScore") is not None and latest["bestScore"] >= 1.0:
                log.info("SUCCESS! Achieved Best score: %s", latest["bestScore"])
                return latest["bestScore"]
            if not response.function_calls and step < 2 and (latest.get("bestScore") or 0) < 1.0:
                response = chat.send_message(
                    f"Current GA6 status: {latest.get('statusText', '')} | Feedback: {latest.get('feedbackText', '')}. "
                    "If score is still below 1, please diagnose and retry."
                )
            else:
                break

        return get_question_state(ga6_page).get("bestScore")
    finally:
        chart_page.close()


def run_login_mode() -> None:
    """Open a headed browser so the user can sign in with Google once and persist the session."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    log.info("Launching headed browser for one-time Google Sign-In...")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(GA6_URL, wait_until="domcontentloaded")
        print("\n=== ACTION REQUIRED ===")
        print("1. In the opened browser window, click 'Sign in with Google' and log in with your IITM account.")
        print("2. Wait until the GA6 questions appear on the page.")
        print("3. This script will detect login automatically.\n")

        for _ in range(180):
            if is_logged_in(page):
                state = get_question_state(page)
                if state.get("found"):
                    log.info("Login detected! Status: %s", state.get("statusText"))
                    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(ARTIFACTS_DIR / "login_verified.png"), full_page=True)
                    state_file = BASE_DIR / "storage_state.json"
                    ctx.storage_state(path=str(state_file))
                    b64 = base64.b64encode(state_file.read_bytes()).decode("ascii")
                    (BASE_DIR / "storage_state.b64.txt").write_text(b64, encoding="utf-8")
                    log.info("Exported verified session to storage_state.b64.txt (%d chars)", len(b64))
                    break
            time.sleep(2)
        ctx.close()
    log.info("Browser profile saved to %s", PROFILE_DIR)


def run_test_mode() -> None:
    """Verify saved browser session, Gemini API key, and git push readiness."""
    log.info("Running readiness check...")
    if not PROFILE_DIR.exists():
        log.error("Browser profile not found. Run: python agent.py --login")
        sys.exit(1)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=True,
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(GA6_URL, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(2000)
        logged = is_logged_in(page)
        state = get_question_state(page)
        ctx.close()

    log.info(
        "Logged in: %s | Question found: %s | isOpen: %s | Best score: %s",
        logged,
        state.get("found"),
        state.get("isOpen"),
        state.get("bestScore"),
    )
    if state.get("found"):
        log.info("Status: %s", state.get("statusText"))

    proc = subprocess.run(
        ["git", "push", "--dry-run", "origin", GITHUB_BRANCH],
        cwd=str(REPO_DIR),
        capture_output=True,
        text=True,
    )
    log.info("Git dry-run exit=%d: %s", proc.returncode, (proc.stdout + proc.stderr).strip())

    client = genai.Client(api_key=GEMINI_API_KEY)
    r = client.models.generate_content(model=GEMINI_MODEL, contents="Reply with OK.")
    log.info("Gemini (%s) test reply: %s", GEMINI_MODEL, (r.text or "").strip())


def run_export_session_mode() -> None:
    """Export the logged-in browser_profile storage state as base64 for cloud deployment."""
    if not PROFILE_DIR.exists():
        log.error("Browser profile not found. Run: python agent.py --login")
        sys.exit(1)
    state_file = BASE_DIR / "storage_state.json"
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=True,
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(GA6_URL, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(2000)
        if not is_logged_in(page):
            ctx.close()
            log.error("browser_profile is not logged in! Run: python agent.py --login")
            sys.exit(1)
        ctx.storage_state(path=str(state_file))
        ctx.close()
    b64 = base64.b64encode(state_file.read_bytes()).decode("ascii")
    out_file = BASE_DIR / "storage_state.b64.txt"
    out_file.write_text(b64, encoding="utf-8")
    print(f"\nExported session to {out_file} ({len(b64)} chars).")
    print("Copy its contents into the GA6_STORAGE_STATE_B64 environment variable on Render/cloud.\n")


def run_monitor_mode(headed: bool = False) -> None:
    """Continuously monitor GA6 and solve 'The chart without a CSV' as soon as it opens."""
    prevent_windows_sleep()
    start_health_server()
    ensure_repo_ready()
    try:
        with sync_playwright() as p:
            browser = None
            if GA6_STORAGE_STATE_B64 and not PROFILE_DIR.exists():
                state_path = BASE_DIR / "storage_state.json"
                state_path.write_bytes(base64.b64decode(GA6_STORAGE_STATE_B64.strip()))
                browser = p.chromium.launch(headless=not headed)
                ctx = browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": 1280, "height": 900},
                )
            else:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR),
                    headless=not headed,
                    viewport={"width": 1280, "height": 900},
                )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            log.info("Navigating to %s", GA6_URL)
            page.goto(GA6_URL, wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(3000)

            if not is_logged_in(page):
                HEALTH_STATE["status"] = "not_logged_in"
                log.error("Not logged in to GA6! Run `python agent.py --login` (or refresh GA6_STORAGE_STATE_B64).")
                ctx.close()
                if browser:
                    browser.close()
                return

            HEALTH_STATE["status"] = "monitoring"
            log.info("Logged in and monitoring #hq-night-chart-server every %ds...", POLL_INTERVAL_SECONDS)
            poll_count = 0
            while True:
                poll_count += 1
                HEALTH_STATE["polls"] = poll_count
                state = get_question_state(page)

                if not state.get("found"):
                    log.warning("Question card not found on poll #%d; reloading page...", poll_count)
                    page.reload(wait_until="networkidle", timeout=30000)
                    page.wait_for_timeout(2000)
                    state = get_question_state(page)

                if state.get("found"):
                    best = state.get("bestScore")
                    HEALTH_STATE["best_score"] = best
                    HEALTH_STATE["last_status"] = state.get("statusText", "")
                    if best is not None and best >= 1.0:
                        HEALTH_STATE["status"] = "solved"
                        log.info("Question already solved! Best score: %s. Keeping health server alive.", best)
                        break

                    if state.get("isOpen"):
                        HEALTH_STATE["status"] = "solving"
                        log.info("CHART OPENED! Status: %s | Triggering solver...", state.get("statusText"))
                        score = solve_and_submit(ctx, page, state)
                        if score is not None and score >= 1.0:
                            HEALTH_STATE["status"] = "solved"
                            HEALTH_STATE["best_score"] = score
                            log.info("Solved with score %s!", score)
                            break
                        HEALTH_STATE["status"] = "monitoring"
                        log.info("Solver finished with score=%s; continuing to monitor.", score)
                    elif poll_count == 1 or poll_count % 4 == 0:
                        log.info("Poll #%d: %s", poll_count, state.get("statusText"))

                if poll_count % RELOAD_EVERY_POLLS == 0:
                    log.info("Periodic page refresh (poll #%d) to keep session fresh...", poll_count)
                    page.reload(wait_until="networkidle", timeout=30000)

                time.sleep(POLL_INTERVAL_SECONDS)

            ctx.close()
            if browser:
                browser.close()
            if HEALTH_STATE.get("status") == "solved":
                log.info("Solved! Idling to keep /health responding 200 OK.")
                while True:
                    time.sleep(60)
    finally:
        restore_windows_sleep()


def main() -> None:
    parser = argparse.ArgumentParser(description="GA6 'The chart without a CSV' overnight agent")
    parser.add_argument("--login", action="store_true", help="Open headed browser for one-time Google Sign-In")
    parser.add_argument("--export-session", action="store_true", help="Export browser_profile session as base64 for cloud deploy")
    parser.add_argument("--test", action="store_true", help="Verify login, GitHub, and Gemini readiness")
    parser.add_argument("--headed", action="store_true", help="Run monitor mode with visible browser window")
    args = parser.parse_args()

    if args.login:
        run_login_mode()
    elif args.export_session:
        run_export_session_mode()
    elif args.test:
        run_test_mode()
    else:
        run_monitor_mode(headed=args.headed)


if __name__ == "__main__":
    main()
