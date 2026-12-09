---
name: skill-filter
description: Step 2 of Skill Scan. Takes the latest scan and keeps only the new skills that fit the user's work, leaving out any they already have. Use after skill-scan, or when the user says "which of these skills fit me", "filter the skills", or "what should I install".
license: MIT
---

# Skill Filter

Step 2 of 3. `SCAN` means `python3 <skill-scan folder>/scripts/skillscan.py`. The `skill-scan` folder sits next to this one. Run `SCAN new` to list the skills from the last scan that the user doesn't have and hasn't been shown. A long list comes in pages, so read them all (`SCAN new --page 2`) before you choose. If there's no scan, or it's more than 31 days old, run `skill-scan` first.

## Know the user

Keep a short profile at `~/.skill-scan/profile.md`: what they do, the jobs they repeat, the tools they use, how they write, how their things look, how they build. Keep it under 40 lines.

- Build it from what you already know: your memory of them, their CLAUDE.md or AGENTS.md, the project you're in, and the skills they have (`SCAN installed`).
- Only look in places the user has already given you. Don't go through their email, messages or documents for this.
- If you know almost nothing, ask three questions: what do you do, what did you do by hand this week, and what do you wish Claude did better?
- On a first run, show them the profile and let them correct it. If nobody is there (a scheduled run), write it from what you have, skip the questions and say in the report that it needs checking. Never put passwords, client names or private numbers in it.
- The profile stays on their computer.

## Choose

1. Start from the `SCAN new` list. It has already left out the skills they have and the ones from earlier scans. Big repos end with names only. If a name fits, `SCAN fetch` can still get it.
2. Drop any skill that does the same job as one they have, even under another name. Say which one covers it. If two new ones do the same job, keep the better one.
3. Score what's left from 0 to 3 on each question: do they do this job, how often, and is it clearly better than asking Claude without the skill?
4. Keep the top five at most, each scoring 5 or more out of 9. Don't round up. Keeping none is a good answer. Every extra skill takes up room in Claude's memory.
5. Stars show that people are looking at a repo. They don't show that a skill is good or safe, so use them only to break a tie.

## Report

One line per skill: the name, the repo as a link, the stars it gained, and why it fits this person, naming the job it helps with. Then one line for the near misses and what ruled them out.

The list ends with AI repos that have no skills inside. Name up to three that fit this person's work as "worth a look". They're tools to read about, so don't install them.

Go on to `skill-customise` with the ones you kept. It gets each one ready for the user's review; only they can approve an install. If you kept none, run `SCAN done` and say there was nothing worth adding this time.
