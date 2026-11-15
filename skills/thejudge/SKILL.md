---
name: thejudge
description: Drive a running The Judge instance (the video-link analysis pipeline) from Claude. Use when the user wants to queue Reels, Shorts or TikTok links, check the queue, read or compare reports, re-analyze a video, import a WhatsApp backlog, run the weekly GitHub recommendations, or give feedback on a report.
---

# The Judge (operator)

The Judge runs on the user's own Linux server and exposes a CLI. Reach it over SSH. Ask the
user once for their SSH target (an alias or `user@host`) and use it as `$JUDGE_SSH`. All commands
run from `~/thejudge` on the server with `.venv/bin/thejudge`.

## Rules
- **Never print, request or store secrets**: the Claude token and the dashboard password live in the
  server's `.env`. To change them, give the user `ssh -t $JUDGE_SSH bash thejudge/deploy/set-token.sh`
  or `set-password.sh` to run themselves.
- Never touch the server's networking, firewall or SSH config without asking first.
- Re-analysis and recommendation runs use the user's Claude quota: say so before bulk runs.
- Nothing a video recommends gets installed by you. Reports only.

## Commands
```bash
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge queue'                  # counts and recent jobs
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge add <url> [<url>...]'   # queue links (duplicates skipped)
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge requeue <job_id>'       # re-analyze (costs quota)
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge feedback <job_id> up|down|applied|didnt_work --note "..."'
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge render <job_id>'        # rebuild a report, no LLM
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge recommend --dry-run'    # preview the weekly GitHub search
ssh $JUDGE_SSH 'cd thejudge && .venv/bin/thejudge import whatsapp /tmp/chat.zip --dry-run'
ssh $JUDGE_SSH 'journalctl -u thejudge-worker -n 50 --no-pager'           # why is a job stuck
```
Reports are Markdown files in `thejudge/data/reports/` (`scp` one back to read it).

## Typical flows
- *Save these links*: `add`, then `queue` a few minutes later; each job takes about 3 minutes on a small CPU box.
- *What did we learn*: `queue`, read the latest reports' verdicts and scores, summarize.
- *Reports feel off*: the user's `config/profile.md` and `my_stack.md` steer every score; suggest edits, re-run `requeue` on one job to test.
- *Job failed*: read its `data/jobs/<run_id>/job.log`; `needs_cookies` means Instagram wants a login (see the README).
