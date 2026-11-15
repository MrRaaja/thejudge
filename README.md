<p align="center"><img src="src/thejudge/web/static/judge-banner.png" alt="Pixel-art courtroom with a judge's bench, gavel and scales" width="768"></p>

# The Judge

Send a video link (Instagram Reel, YouTube Short, TikTok) and get back a self-contained `.md`
report that includes:
- what the video says and shows (transcript and on-screen text);
- whether it is real and current (GitHub repos checked through the API);
- how relevant and useful it is to *you*, with scores from 1 to 10 and a verdict
  (apply now / try later / reference / skip);
- steps to apply it, and a security note for every repo, skill or MCP server it mentions.

It is built for people who save lots of "this AI tool is amazing" videos and never get to check
them. It runs on a small Linux box (tested on an Intel N150 with 7 GB RAM, no GPU). The LLM is
**headless Claude Code under your own subscription: no API key.** The backend is pluggable, so a
local Qwen (any OpenAI-compatible server) can take over some steps.

<p align="center"><img src="docs/dashboard.png" alt="The Judge dashboard: the judge asks for a reel to read, with the queue, search and filters below" width="720"></p>

> Status: working, used daily by its author. Not tested on Windows or macOS servers.

## How it works

```
URL ─► ingest (normalize, dedupe key)
    ─► fetch (yt-dlp, cookies optional)            data/jobs/<id>/fetch/
    ─► perceive (watch-skill: Whisper, frames, OCR, plus a tesseract pass for Hebrew)
    ─► extract entities (regex + LLM, "extract" step: haiku)
    ─► verify repos (GitHub API: stars, last push, license, README/tree risk flags)
    ─► analyze (LLM, "analyze" step: sonnet, validated JSON)
    ─► report                                       data/reports/<date>-<title>-<id>.md
```

Video text is treated as hostile. The analysis LLM has **no tools**: `--tools ""` and
`--restricted`, no MCP servers, and a per-job working directory. Untrusted text is delimited
in the prompt. Nothing a video recommends is ever installed; The Judge only reports.

### Which frames does it look at?

Frame choice is done by [watch-skill](https://pypi.org/project/watch-skill/), the perception
library The Judge calls, not by The Judge itself:
1. **Scene detection** with PySceneDetect's `ContentDetector`. It is a change threshold, not "any
   pixel difference": it scores how much each frame differs from the previous one (average change
   in hue, saturation and brightness) and cuts a scene when the score passes its threshold (27 by
   default, a score rather than a percentage).
2. **Budget:** per scene it takes the first frame and the middle frame, never two candidates less
   than 0.5 s apart, up to `max_frames` (`[perception]` in the config, 24 by default). If the
   scenes give fewer frames than that, it tops up with evenly spaced frames.
3. **Dedup:** each frame gets a perceptual hash, and frames within a Hamming distance of 6 (out of
   64 bits, roughly 10% different) of one already kept are dropped.
4. If watch-skill fails, a plain fallback samples frames at an even interval.

**The model does not see the frames.** Each kept frame is OCR'd (RapidOCR, plus tesseract for
Hebrew and similar scripts) and the analysis gets that text together with the Whisper transcript,
the caption and the metadata. The frames are saved and shown on the report page. (An optional
frame pass that lets Claude read the images exists in the code and is off by default.)

### How does it decide what is relevant to you?

There is no separate personal agent. Two plain text files you write, `config/profile.md` (who you
are, what you build, what you want and don't want) and `config/my_stack.md` (what you already use),
go into every analysis prompt. Claude scores relevance and usefulness from 1 to 10 against them
(the prompt tells it to be strict) and marks novelty ("you already have this") against your stack
and your past reports. Your feedback buttons and past scores also feed the weekly GitHub
recommendations. Change the two files and every future analysis changes with them.

### What it is for

Mostly checking explainer videos about GitHub projects, Claude skills, MCP servers and plugins:
does the repo exist, is it maintained, what do its install steps and permissions really do, and
is it worth your time.

## Setup

You need a Linux server you can SSH into (Ubuntu is what it was built on), plus a Claude
subscription.

On the server, one time:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh          # Python tooling
curl -fsSL https://claude.ai/install.sh | bash           # Claude Code
sudo apt install ffmpeg tesseract-ocr tesseract-ocr-eng  # add tesseract-ocr-heb etc. for other scripts
```

On your PC (Git Bash on Windows works), from the repo root:

```bash
export JUDGE_SSH=me@myserver         # your SSH alias or user@host
./deploy/push.sh                     # copies the code, runs uv sync, installs the systemd units
```

Claude login: run `claude setup-token` on your PC, then:

```bash
ssh -t $JUDGE_SSH bash thejudge/deploy/set-token.sh      # paste the token; it stays hidden
ssh -t $JUDGE_SSH bash thejudge/deploy/set-password.sh   # the dashboard login
ssh $JUDGE_SSH 'sudo systemctl enable --now thejudge-worker thejudge-web thejudge-recommend.timer'
```

Then tell it about you. Copy `config/profile.example.md` to `config/profile.md` and
`config/my_stack.example.md` to `config/my_stack.md`, and edit them: relevance and novelty are
scored against these two files. Optionally copy `config/config.example.toml` to
`config/config.toml` on the server. Those three files never leave your machine: they are
gitignored, and `push.sh` never overwrites the server's copies.

## Usage

All commands run on the server from `~/thejudge` (prefix `.venv/bin/`):

```bash
thejudge add <url> [<url>...]                 # queue; duplicates (any URL form) are skipped
thejudge import whatsapp chat.zip --dry-run   # preview what a chat export would queue
thejudge import whatsapp chat.zip             # queue every video link, oldest first
thejudge queue                                # counts plus recent jobs, errors, pause state
thejudge run <url>                            # process one URL now, outside the worker
thejudge requeue 12 | --status needs_cookies  # retry jobs
thejudge feedback 12 up|down|applied|didnt_work --note "..."
thejudge render <run_id>                      # rebuild a report, no LLM calls
thejudge normalize <url>                      # show the dedupe key
```

### The worker (systemd)

`thejudge-worker.service` processes the queue one job at a time:
- **Usage caps:** at most `limits.max_analyses_per_hour` (6) and `max_analyses_per_day` (40),
  so a big WhatsApp backlog doesn't use up your interactive Claude quota.
- **Claude rate limit:** the whole queue pauses with exponential backoff (60 s, 120 s, ...,
  up to 2 h). The pause doesn't count against the job's attempts.
- **Other failures:** the job retries with backoff and stops for good after
  `limits.max_attempts` (3).
- **needs_cookies:** the job waits until you fix the cookies and `requeue` it.

```bash
sudo systemctl status thejudge-worker
journalctl -u thejudge-worker -f            # live log
sudo systemctl stop thejudge-worker         # pause processing; the queue is kept
sudo systemctl start thejudge-worker
```

Each job also has its own log at `data/jobs/<run_id>/job.log`.

### Importing your WhatsApp backlog

1. On your phone, open the chat with yourself, then ⋮ → More → **Export chat** →
   **Without media**. You get a `.txt`, or a `.zip` holding one.
2. Copy it to the server: `scp "WhatsApp Chat with ....zip" $JUDGE_SSH:/tmp/chat.zip`
3. `thejudge import whatsapp /tmp/chat.zip --dry-run`, then run it again without
   `--dry-run`. Add `--since 2026-01-01` to skip old links.

The parser handles Android and iPhone exports, English and Hebrew locales, 12- and 24-hour
times, and messages that span several lines. Each link keeps the date you first saved it.
Media inside the zip is never extracted.

Each job keeps everything in `data/jobs/<job_id>/`:
- `job.log` (JSON lines) and `job.json` (status);
- `perception.json` (transcript and OCR);
- `entities.json`, `verification.json` and `analysis.json`;
- the frames.

Downloaded videos are deleted after `fetch.video_retention_days`.

Exit codes: 0 done, 1 failed or needs cookies, 75 rate-limited (try again later).

## Dashboard

`thejudge-web.service` serves a small dashboard on port 8770 (`[web]` in the config). The look is
pixel art for the header scene and the judge, with Rubik text on dark rounded cards. The fonts
are stored in `static/fonts` (OFL), so pages load nothing from outside the server. Its pages:
- **Videos:** paste one or many links (anything that isn't an Instagram, YouTube or TikTok
  video is skipped). The queue panel refreshes every 4 s and has a Retry button for failed jobs.
- **Table:** search titles, summaries, transcripts, OCR text and repos; filter by verdict or
  tag; sort by any score or date.
- **Export:** tick reports and export them as one combined `.md` or as a `.zip`.
- **Report page:** scores, the rendered report, the frames, the caption, transcript and OCR
  text, earlier analyses of the same video, the job log, Download `.md`, Re-analyze, and the
  feedback buttons (Useful, Not useful, Applied it, Didn't work, with an optional note).
- **Import WhatsApp:** upload a chat export to see a preview first; nothing is queued until you
  confirm.

**Login.** Every page except `/healthz` uses basic auth from `JUDGE_USER` /
`JUDGE_PASSWORD` in `.env`. Without them the dashboard refuses to serve (503). Set or change
them with:

```bash
ssh -t $JUDGE_SSH bash thejudge/deploy/set-password.sh
```

Leave the password empty to get a random one, shown once.

**Reaching it.** By default it listens on `127.0.0.1` only. Put it behind a private network such
as [Tailscale](https://tailscale.com) (`tailscale serve --bg --https=8443 http://127.0.0.1:8770`
gives you HTTPS on your tailnet), or set `host = "0.0.0.0"` in `[web]` and firewall the port to
your LAN. Plain HTTP on a LAN only weakly protects the password, so prefer HTTPS.

**Security.**
- Page content from videos is escaped.
- Markdown is rendered with raw HTML disabled.
- The CSP allows no inline scripts or styles.
- Frames are served only from inside a run folder.

```bash
sudo systemctl status thejudge-web
journalctl -u thejudge-web -f
```

**Local development** (your PC, with its own `data/`):

```bash
JUDGE_DEV_NOAUTH=1 uv run thejudge web
```

The `JUDGE_DEV_NOAUTH=1` switch turns off the login for connections from 127.0.0.1 only. It
is for the PC alone: never set it on the server, because `tailscale serve` also connects from
127.0.0.1.

## Sharing from your phone (Android)

The dashboard is an installable web app (PWA) with a share target, so a Reel goes into the queue
straight from Instagram's Share button.

1. On the phone, open the dashboard's **HTTPS** address in Chrome and log in. It must be HTTPS:
   Android only installs web apps from HTTPS (for example your Tailscale address).
2. Chrome menu (⋮) → **Add to home screen** → **Install**. The Judge icon (a gavel) appears with
   your apps.
3. In Instagram, YouTube or TikTok: **Share** → **The Judge** (it may be under "More" the first
   time). The app opens on a short page from the judge: queued, already in the library, or no
   video link found. The worker takes it from there.

Notes:
- The manifest and the two icons are the only pages served without a login (browsers fetch them
  without credentials); they contain nothing private.
- Sharing only queues a link when Chrome says you started it yourself (`Sec-Fetch-Site: none` or
  `same-origin`). If another website tries to open `/share`, you get an **Add to queue** button instead.
  Any change request (POST) that a browser marks cross-site is refused with 403.
- If **The Judge** doesn't show in the share sheet, uninstall the icon and install it again from
  Chrome's menu. Android needs the install to finish as a real app (a "WebAPK"), not a bookmark.

## Recommendations and clusters

**For you.** Once a week (`thejudge-recommend.timer`, Sundays around 09:00), The Judge looks for GitHub
repos that suit you:
1. **Interests.** Weights for tags, tools, skills, MCP servers and repo names come from your reports'
   scores and verdicts and from your feedback (Useful and Applied it count up; Not useful and Didn't
   work count down). Saved and dismissed recommendations count too, and so do the fixed
   `profile_terms` in `[recommend]`.
2. **Search.** Up to 8 GitHub repository searches: the fixed seeds (Claude skills, MCP servers,
   Claude Code plugins), plus one search per strong interest. It skips forks, archived repos, repos
   with no push in 180 days, repos under 15 stars, and anything already in a report or already
   recommended.
3. **Checks.** The 8 best matches get the same README and file-tree risk flags as repos mentioned in
   videos: pipe-to-shell installs, hooks, settings, binaries, brokerage access, no licence, and so on.
4. **Score.** One tool-less Claude call (the `recommend` step, sonnet) scores the shortlist 1-10
   against your profile and stack. You get a reason, how to try it and a security note. README text is
   fenced as untrusted, like video text.

The **For you** page lists everything scored 4+, with Save and Dismiss, and folds away low scores.
Scores of 6+ also appear on the Library page. Dismissed repos never come back. Nothing is ever
installed.

```bash
thejudge recommend --dry-run      # search and check only: no Claude call, nothing stored
thejudge recommend                # a full run now (same as: sudo systemctl start thejudge-recommend)
systemctl list-timers thejudge-recommend.timer
journalctl -u thejudge-recommend
```

**GitHub limits without a token:** 10 searches per minute, so searches are spaced about 7 s apart,
and 60 other requests per hour, enough for one run. The PC and the server share one home IP address,
so runs from both in the same hour share that quota. A rate limit ends the run early, and the next
run carries on. Add a `GITHUB_TOKEN` (a read-only fine-grained token with no permissions) to the
server's `.env` for 5000 requests per hour.

**Clusters.** The Clusters page groups reports that share at least two repos, skills, tools or tags
(generic ones like "claude" or "hype" don't count), or one shared term plus a similar title. A report
in a cluster links to its neighbours. `thejudge clusters` prints the same list.

## Instagram cookies (only if needed)

Public Reels downloaded fine without cookies in testing. If a job ends with
`needs_cookies`:

1. In Chrome on the PC, install the **"Get cookies.txt LOCALLY"** extension. It exports
   locally and uploads nothing.
2. Log in to instagram.com, ideally with a spare account. Then click the extension and
   choose Export (Netscape format).
3. Copy the file to the server and lock it down:
   `scp cookies.txt $JUDGE_SSH:thejudge/data/cookies.txt`, then
   `ssh $JUDGE_SSH chmod 600 thejudge/data/cookies.txt`.
4. Set `paths.cookies_file = "data/cookies.txt"` in `config/config.toml`, or pass
   `--cookies data/cookies.txt` for one run.

Cookies expire, so re-export when `needs_cookies` comes back.

## Switching a step to Qwen (or any OpenAI-compatible server)

In `config/config.toml`:

```toml
[llm.backends.qwen]
type = "openai_compatible"
enabled = true
base_url = "http://<qwen-host>:8000/v1"   # vLLM; Ollama is http://<host>:11434/v1
model = "qwen3"
api_key_env = ""                          # or the name of a variable in .env
json_mode = "json_schema"                 # json_schema | json_object | none
max_tokens = 4096
# extra = { chat_template_kwargs = { enable_thinking = false } }   # Qwen3 on vLLM: skip reasoning

[llm.steps]
extract = "qwen"      # cheap, mechanical: a good first candidate
analyze = "claude"    # keep the judgment on Claude
```

Then check it before the worker relies on it:

```bash
.venv/bin/thejudge llm-check qwen          # or: llm-check --step extract
```

It sends one tiny JSON question and prints the model, the time and whether the answer was right.

How the backend behaves:
- **No tools, ever.** The request has no `tools` field, so hostile video text can only change the
  answer, never cause an action. The prompts still fence untrusted text the same way as for Claude.
- **JSON.** By default the schema goes in `response_format` (vLLM, llama.cpp and recent Ollama
  constrain decoding to it). A server that rejects that with HTTP 400 gets one retry asking for a plain
  JSON object, with the schema in the system prompt. Replies are cleaned first: Qwen3 `<think>` blocks,
  code fences and chatter around the JSON are dropped. Pydantic validation and one retry still apply.
- **Limits.** HTTP 429 and 503 (overloaded or still loading the model) count as rate limits, so the
  worker pauses the queue instead of failing the job. A reply cut off by `max_tokens` is an error.
- **Images** (frames) are sent as data URLs and must be inside the job directory, like with Claude.

It is tested against a mock server and a throwaway fake on the PC, not yet against a real Qwen
server: the server doesn't exist yet, and a small CPU-only box can't run a model usefully.

## Development

```bash
uv run --group dev pytest -q      # on the PC; no server, LLM or network needed
```

See `CLAUDE.md` for architecture, rules and the facts verified on the server.

## Skills for Claude Code

`skills/` holds two Claude Code skills:
- `skills/judge-a-video`: how to judge a video the way The Judge does (hostile-input rules, the
  scoring rubric, the report shape). Works without the server.
- `skills/thejudge`: drives a running The Judge from Claude (queue links, read reports, give feedback).

Copy a folder into `~/.claude/skills/` to install it.

## Legal

Downloading videos may be restricted by the terms of the platform you fetch from. Use The Judge
for your own saved links and at your own responsibility. It is released under the MIT licence
(see `LICENSE`); the fonts under `static/fonts` are SIL OFL. All pixel art is original and drawn
by `scripts/make_pixel_art.py`.
