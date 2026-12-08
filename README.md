# Skill Scan

Skill Scan keeps your Claude up to date with new skills. It's three skills that run one after the other, on a schedule you pick:

1. **Scan** (`skill-scan`) reads GitHub's trending repos and keeps the ones about AI.
2. **Filter** (`skill-filter`) uses what Claude knows about your work to pick the skills that fit, and leaves out any you already have.
3. **Customise** (`skill-customise`) rewrites each one for you, checks it for anything risky, then installs it. A web design skill gets your design system. A writing skill gets your tone of voice. A coding skill gets your stack and conventions.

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

## Set it up

The first run asks three questions: how often to run (every week, fortnight or month), whether the skills are for Claude or Codex, and whether to ask you before it installs anything. Then it offers to create the scheduled task.

In the Claude desktop app you can make the task yourself: open the Code tab, then **Scheduled**, **New task**, **Set up manually**, and turn on **Only on this computer** under **Advanced settings**. Your computer has to be awake with the app open when it runs.

## Use it

| Say | What happens |
| --- | --- |
| "run skill scan" | all three steps, now |
| "what new skills are out?" | the scan and the filter |
| "install them" | installs the skills waiting from the last scheduled run |
| "make this skill mine: \<GitHub link\>" | customises one skill you found yourself |
| "change skill scan to monthly" | changes the setting and the scheduled task |

## It asks before it installs

A skill is a set of instructions from a stranger, and some come with scripts that run on your computer. So by default Skill Scan gets everything ready and waits for your yes.

You can switch it to install by itself. Even then it only does that for GitHub owners you've named, and only when the skill is plain instructions with nothing flagged.

Before any install it looks for things like hidden text, commands that download and run something, and attempts to reach your saved keys. If it finds one, the skill isn't installed. The check looks for known patterns, so it can miss things. Read what it shows you.

## What it keeps, and where

Everything is in `~/.skill-scan/` on your computer: your settings, a short profile of your work, the last scan, skills waiting for you, and backups of any skill it replaced. It only reads public GitHub pages and doesn't send your profile to GitHub or to us. Claude or Codex reads the profile while it works, the same as any other file you give it.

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
