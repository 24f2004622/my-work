# GA6 Chart Agent — "The chart without a CSV"

Autonomous Playwright + Gemini daemon that monitors `https://exam.sanand.workers.dev/tds-2026-09-ga6` while you sleep, extracts the chart as soon as it opens, publishes the required files to GitHub (`24f2004622/my-work`), and submits the link on GA6 before the question closes.

## Setup & Usage

1. **One-time Google Sign-In** (saves your session in `./browser_profile`):
   ```powershell
   python agent.py --login
   ```
2. **Verify readiness** (checks saved session, `git push --dry-run`, and Gemini API):
   ```powershell
   python agent.py --test
   ```
3. **Start the overnight monitor** (keeps Windows awake while running):
   ```powershell
   python agent.py
   ```
   (Use `python agent.py --headed` if you want to watch the browser window.)
