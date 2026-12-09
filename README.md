# Skill Scan

Skill Scan keeps your Claude up to date with new skills. It's three skills that run one after the other, on a schedule you pick:

1. **Scan** (`skill-scan`) reads GitHub's trending repos and keeps the ones about AI.
2. **Filter** (`skill-filter`) uses what Claude knows about your work to pick the skills that fit, and leaves out any you already have.
3. **Customise** (`skill-customise`) rewrites each one for you and checks it for prompt injection and malicious code. A web design skill gets your design system. A writing skill gets your tone of voice. A coding skill gets your stack and conventions.

> **Human review required.** Skill Scan never installs a skill by itself. You read each skill's review and approve it in your own terminal. Claude can't do that step for you. [How it works](#human-review-required).

## Install

You need Claude Code (in the terminal, or the Code tab of the Claude desktop app) or Codex, plus Python 3.9 or newer. It has to save skills on your computer, so it won't work in a chat on the Claude website or phone app.

**The easy way.** Paste this into Claude Code:

```text
Install Skill Scan for me from https://github.com/Richardeve1997/skill-scan. Copy the three folders inside "skills" into ~/.claude/skills/ and change nothing in them. If I already have a folder with one of those names, stop and ask me. Then run skill-scan and set it up with me.
```

For Codex, paste the same thing with `~/.agents/skills/` in place of `~/.claude/skills/`.

**As a Claude Code plugin.** Run these two lines in a terminal:

```bash
claude plugin marketplace add Richardeve1997/skill-scan
claude plugin install skill-scan@artofthepossible
```

Then open Claude Code and say "set up skill scan".

Skill Scan is a skill from a stranger too, so read it before you install it: the three `SKILL.md` files and `skills/skill-scan/scripts/skillscan.py`.

## Set it up

The first run asks two questions: how often to run (every week, fortnight or month), and whether the skills are for Claude or Codex. Then it offers to create the scheduled task.

In the Claude desktop app you can make the task yourself: open the Code tab, then **Scheduled**, **New task**, **Set up manually**, and turn on **Only on this computer** under **Advanced settings**. Your computer has to be awake with the app open when it runs.

## Use it

| Say | What happens |
| --- | --- |
| "run skill scan" | all three steps, now |
| "what new skills are out?" | the scan and the filter |
| "show me the skills waiting" | goes through each skill that's ready for your review, and gives you the command to approve it |
| "make this skill mine: \<GitHub link\>" | customises one skill you found yourself |
| "change skill scan to monthly" | changes the setting and the scheduled task |

## Human review required

A skill is a set of instructions from a stranger. Claude follows them, and some come with scripts that run on your computer. So every skill goes through three steps, and the last one is yours.

1. **Check.** Skill Scan reads every file and looks for two kinds of trouble:
   - **Prompt injection:** orders aimed at the AI, like "ignore your instructions" or "don't tell the user", including ones hidden with invisible characters, encoding, look-alike letters or backwards text.
   - **Malicious code:** downloads that run, back doors, reaching for your saved keys, passwords or crypto wallets, sending your data to a collection site, wiping files, and switching off permission prompts or your computer's security.

   If it finds one of those, the skill can't be installed. Anything else worth a second look gets flagged, and Claude explains it in plain words.
2. **Review.** It writes a `REVIEW.md` for each skill: what the check flagged, what Claude changed from the author's version, and the full text of every file that will be installed, with invisible characters shown.
3. **You approve.** You run one command in a terminal. It shows the findings again and asks you to type the skill's name. That installs it and backs up any older copy.

Claude, Codex and scheduled runs can't do step 3, and no setting turns it off. If a skill changes after its review, it has to be reviewed again. Every approval is logged in `~/.skill-scan/approvals.jsonl`.

The check looks for known patterns, so it can miss things. That's why a person reads it. The terminal step stops an AI from being talked into installing a skill. It can't stop software you've already let run on your computer.

## What it keeps, and where

Everything is in `~/.skill-scan/` on your computer: your settings, a short profile of your work, the last scan, skills waiting for your review with their `REVIEW.md`, a log of what you approved, and backups of any skill it replaced. It only reads public GitHub pages and doesn't send your profile to GitHub or to us. Claude or Codex reads the profile while it works, the same as any other file you give it.

To remove a skill, delete its folder from `~/.claude/skills/`. To remove Skill Scan, delete its three folders, the scheduled task and `~/.skill-scan/`.

## Limits

- GitHub has no official feed for trending repos, so the scan reads the public page. If GitHub changes that page, the scan stops and tells you.
- GitHub allows 60 free lookups an hour, so a scan opens the 45 most promising AI repos. Set `GITHUB_TOKEN` to open 100.
- Trending leans towards software. If you run a shop or a clinic, some weeks nothing will fit, and it will say so.
- From a very large collection it reads the first 25 skills and lists the names of the rest.

## Tests

```bash
python3 -m unittest discover -s tests
```

Made by [Art of the Possible](https://theaotp.com). MIT licence. The skills it finds belong to the people who wrote them, under their own licences.
