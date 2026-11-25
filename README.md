
# AI4ALL Energy Chat Dashboard

A local AI assistant with multiple modes (Chat, Code, Web, Image Analysis) and energy usage tracking.

## Quick Start (Windows)

1. **Extract** this folder anywhere on your computer
2. **Double-click `setup.bat`** (one-time — installs everything you need)
3. **Double-click `start.bat`** (launches the app each time you want to use it)

The app will open in your browser automatically at http://localhost:5173.

## What `setup.bat` Does

The setup script checks for and installs all prerequisites:
- **Python** — if missing, opens the download page for you
- **Node.js** — if missing, opens the download page for you
- **Ollama** — downloads and installs automatically if missing
- Sets up the backend (Python virtual environment + packages)
- Sets up the frontend (npm packages)
- Downloads the AI model (about 18 GB)

You only need to run setup once. It's safe to re-run if something goes wrong.

## What `start.bat` Does

- Starts Ollama (AI model server) if not already running
- Starts the backend API server
- Starts the frontend dev server
- Opens the app in your browser

To stop everything, close the "AI4ALL" window.

## Available Modes

| Mode | Description |
|------|-------------|
| Chat | General conversation, documents and pictures. **Deep think** turns on the model's thinking before it answers |
| Code | At this Mac: an agent that reads and writes files and runs commands. Online: a coding assistant that writes and explains code and reads attached files, but can't run anything |
| Web | Chat with web search |
| Conduct | The conducting log (→ Log on an answer) and its reference |

Pictures are asked about in Chat or Web, attached to the question (the Image tab was removed:
it called the same model, and timed out on large photos). Every prompt and answer has a
**Copy** button under it.

The model menu at the top is a mock-up for the study: people can pick any name on it
(`"menu"` in `backend/configs/models.json`), and every answer still comes from qwen3.8:27b. The
name they picked is kept in the study record.

Every mode uses one model, **qwen3.8:27b**, so energy readings can be compared across modes
and people. It's set in `backend/utilities/main_model.py` and `backend/configs/models.json`,
and stays loaded in memory for an hour after the last prompt (`UNESS_KEEP_ALIVE` in
`backend/.env`). Document search also uses the small `nomic-embed-text` model.

### Attaching files

Every mode has the same prompt box: 📎 **Attach**, or paste or drop files onto it, then type and
press Enter. Attached files show as chips above the box, and their names under the message.

| Mode | Takes |
|------|-------|
| Chat, Web | Documents (PDF, Word, text, Markdown, CSV), kept for later questions ("stored docs"), and pictures, seen with that question and shown in the message |
| Code (this Mac) | Any file, saved in `agent_files/` in the agent's folder |
| Code (online) | Code and text files, given to the assistant to read |

Pictures are shrunk to 1536 px on their longest side before the model sees them: a full-size
phone photo took over a minute to read.

Pictures inside documents are read too:

- When a PDF or Word file is attached, the model looks once at each page with a chart, diagram
  or photo (or each picture, in Word) and writes a description of it into the document, with
  its page. Scanned pages are transcribed. Document search then finds figures like any text.
  Tables and equations aren't figures: their text is already read.
- That takes about 10–15 seconds and 100–150 mWh per figure page, charged to the person who
  attached the file. At most 10 per document (`UNESS_MAX_FIGURE_PAGES` in `backend/.env`); the
  rest are noted.
- When a question needs detail the description doesn't have (an exact value, a small label),
  the model looks at the page itself ("Looking at page 3 of report.pdf"), at most twice per
  answer. PDFs are kept beside the document index for this and removed with it.

### Document search (RAG)

When documents are stored, each question in Chat or Web is sent with the 6 passages from them
that best answer it, and the answer cites them as [1], [2]. **Sources from your documents** under
the answer lists them (file, page, section); click one, or a citation, to read the passage.

- **Reading:** PDFs by paragraph, with section headings, without the running header and footer
  or the reference list; Word files with their tables; CSVs with every row (up to 2,000).
- **Searching:** by meaning (embeddings, `nomic-embed-text`) and by exact words (BM25) together,
  so drug names, gene symbols, abbreviations and numbers are found too. A follow-up question is
  searched together with the one before it.
- **Docs only** (Chat, next to Deep think): answers from the documents alone, and says when
  they don't have the answer instead of using general knowledge.
- Settings are at the top of `backend/utilities/rag_store.py`.

**Measuring it:** `backend/eval/` has 43 questions about 6 open-access papers (53 pages, mostly
two-column, including a drug trial) with the passage that answers each. From `backend/`:

```bash
.venv/bin/python -m eval.rag_eval --fetch
```

prints how often the answer is among the passages found, and appends a row to
`eval/results.csv`. `--opt NAME=VALUE` tries another setting (e.g. `--opt HYBRID=false`).
November 2026: the answer was in the top 5 for 54% of questions before this upgrade, 95% after
(98% in the 6 the model gets).

On another machine, set Ollama's context length to 32K (Ollama → Settings → Context length, or
`OLLAMA_CONTEXT_LENGTH=32768`): Uness is tuned for it, and some Ollama versions default lower.

## Manual Setup (Developers)

If you prefer to set things up manually:

### Backend
```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port 8000 --reload
```

### Frontend
```bash
cd energy-chat-dashboard
npm install
npm run dev
```

### Ollama
```bash
ollama serve
ollama pull qwen3.8:27b
ollama pull nomic-embed-text
```

## Requirements

- Windows 10 or 11
- At least 32 GB of memory and ~22 GB free disk space (for the model + dependencies)
- NVIDIA GPU (optional — enables GPU power monitoring in the energy dashboard)

## Running as a server (macOS)

Lets people you invite use the app from anywhere, each with their own private chats, documents
and energy totals, while their prompts run on this Mac. Design and decisions: `SERVER_STAGE1.md`.

Before you start:
- The Mac has to stay on, awake and logged in to your account.
- Prompts run one at a time. Others see "Waiting in line — N ahead of you".
- You can read everyone's files on this Mac. Tell people that when you invite them.
- If this is an institution's machine or network, check with IT before putting it online.

### 1. Run it in the background

```bash
server/server.sh install
```

This builds the app, makes sure Ollama is running, starts the server, and starts it again at
every login or if it crashes. While it runs, the Mac won't go to sleep on mains power; on battery,
or with the lid closed, it still can.

At this Mac the app is **http://localhost:8000**, with no sign-in and every feature.

| Command | |
|---|---|
| `server/server.sh status` | what's up, and whether Funnel is on |
| `server/server.sh logs` | follow the server log |
| `server/server.sh uninstall` | stop the background server |
| `server/server.sh start` | run it in the terminal instead (Ctrl+C stops it) |

`./start.sh` (development mode) won't start while the background server is installed.

### 2. Put it online with Tailscale Funnel (once)

Free, and only you need a Tailscale account; people you invite just open a link. On macOS,
Funnel needs Tailscale's open-source command-line version from Homebrew. The App Store app and
the app from tailscale.com don't support Funnel, so quit and remove them first if you have them.

```bash
brew install --formula tailscale
```
```bash
sudo brew services start tailscale
```
```bash
sudo tailscale up
```
(prints a link: sign in to create your Tailscale account)
```bash
sudo tailscale funnel --bg 8100
```
The first time, this prints a link to approve Funnel for your account. Approve it and run the
command again. It then shows your public address, like `https://my-mac.tail1234.ts.net`. If it
mentions MagicDNS or HTTPS, turn those on at login.tailscale.com/admin/dns and try again.

Put that address, without `https://`, in `backend/.env`:

```
UNESS_PUBLIC_HOST=my-mac.tail1234.ts.net
```

and restart the server so it picks it up: `server/server.sh install`.

Check it: on your phone, with Wi-Fi off, open the address. You should see the sign-in page.

To take it offline again: `sudo tailscale funnel --https=443 off`.

### 3. Invite people

At http://localhost:8000: click **This Mac** (top right) → **Users** → **Create invite link**, and
send the link yourself. It works once, for 7 days. The same page lets you change someone's role,
disable them, send a password-reset link, or delete them.

Roles: **User**; **Study participant**, a user whose use of Uness is recorded (below); and
**Admin**, who can also invite and manage people and models.

### Study participants

For a study participant, Uness records every prompt and answer in every mode (with the files
attached, Deep think, the model name picked in the menu, energy and time) and how they use the
app: tabs, new and opened chats, copies, attachments, the model menu, the page being hidden or
shown, signing in and out. One file per person: `backend/userdata/_study/<username>.jsonl`. It
stays when they delete a chat or their account is deleted.

Participants see **Recorded for the study** at the top of the app, and their invite page says
so before they make the account. Make sure they've agreed before you send a study invite.

Download in **Settings → Users → Study recordings**: everyone's prompts and answers as one CSV,
or a person's answers (CSV) or full record (JSONL).

To sign in as yourself from another device, first set a password under **This Mac → Account**.

### Web search

The Web tab needs no API key. It searches with DuckDuckGo and other engines (through the `ddgs`
package) and reads pages directly from this Mac.

Privacy:
- Search engines and websites only see this Mac, never who asked: no account details or cookies.
- Before a search leaves the Mac, emails, phone numbers, IP addresses and long ID, card or account
  numbers are removed, and the model is told to keep names and other personal details out of its
  searches. The status line ("Searching the web for: …") shows exactly what was sent.
- Searches and page addresses aren't written to the server log.
- Pages are only read from public internet addresses, so nobody can use Web to reach this Mac or
  your local network.

Search engines may briefly slow down bursts of automated searches; if that happens, Web says so
and you can try again a minute later.

### Right now

Everyone sees, above **Session energy** in the sidebar, how many people used U.ness in the last 5
minutes and what's in line: "1 running, 2 waiting", or "1 ahead of yours" while their own prompt
waits. Open **Session energy** for the same numbers in detail. Only counts, never names.

### Compared with a cloud AI

Each Chat, Web and Image answer shows the energy it took here and, next to it, an estimate for the
same answer on GPT-4o: `⚡ 65 mWh · GPT-4o, estimated: ~160 mWh`.

- The estimate scales [Epoch AI's published estimate for GPT-4o](https://epoch.ai/gradient-updates/how-much-energy-does-chatgpt-use)
  (about 0.3 Wh for a 500-token answer, more for long inputs) by the tokens the answer used: its
  thinking, the searches and pages read, the image. Conversation the model has already read isn't
  counted on either side. The method is in `backend/utilities/cloud_estimate.py`.
- It's an estimate, not a measurement, and a cloud model may write a different (often better)
  answer. Our figure is this Mac's chips only; the cloud figure includes servers and cooling.
- Other published figures: Google measured
  [0.24 Wh for a median Gemini text prompt](https://cloud.google.com/blog/products/infrastructure/measuring-the-environmental-impact-of-ai-inference)
  (0.14 Wh of it the AI chips), and OpenAI states
  [0.34 Wh for an average ChatGPT query](https://blog.samaltman.com/the-gentle-singularity).
  Anthropic hasn't published a figure for Claude.

### Energy report (admins)

**Energy report** in the sidebar (or **This Mac → Users → Energy report** on a phone) starts with
**Right now**: who used U.ness in the last 5 minutes, by name, and who is running or waiting, and
for what (a chat, a web search…). Below that, energy use for the last 7, 30 or 90 days or all
time: totals, a chart per day, and breakdowns by person, mode and model. **Download CSV** gives every recorded prompt (date, user, mode, model,
energy in Wh, and duration in ms for prompts recorded from now on) for analysis elsewhere.

### What people online can't use

Agent mode and the Code tab's agent (they run commands on this Mac; online, Code is an assistant
without tools), the test runner, downloading or deleting models, and opening files on this Mac.
These still work for you at the Mac.

### Backups and files

- `backend/userdata/`: the accounts database and everyone else's data. Deleted users' files go
  to `backend/userdata/_deleted/`; study recordings are in `backend/userdata/_study/`.
- Yours stay where they always were: `backend/chats/`, `backend/images/`, `backend/rag_cache/`,
  `backend/reports/` (energy history) and `conduct_logs/`.
- Settings: `backend/.env`. Every option is listed in `backend/.env.example`.

## Notes

- Any issues, send an email to raa60@sfu.ca
