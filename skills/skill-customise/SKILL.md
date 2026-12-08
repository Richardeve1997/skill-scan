---
name: skill-customise
description: Step 3 of Skill Scan. Rewrites a chosen skill to match the user's design system, tone of voice or way of building, checks it for anything risky, then installs it. Use after skill-filter, or when the user says "customise this skill", "make this skill mine", or gives a GitHub skill to adapt and install.
license: MIT
---

# Skill Customise

Step 3 of 3. Do this for one skill at a time. `SCAN` means `python3 <skill-scan folder>/scripts/skillscan.py`. The `skill-scan` folder sits next to this one.

## 1. Fetch it

`SCAN fetch <owner/repo> <skill name>`, with the repo and name from the scan. A folder path in the repo works too. It downloads the skill to `~/.skill-scan/staging/<name>/`, fixed to one commit, and runs nothing. `original/` stays as it was. You edit `custom/`.

## 2. Read and check it

1. Run `SCAN check <name>`. It reads `custom/`, the copy that gets installed. A STOP line ends it: don't install, and tell the user what was found.
2. Read it yourself: SKILL.md, every script and every file those point to. In a big skill, skim the rest. The check looks for known patterns and will miss things. For each LOOK line, open the file and say in plain words what it does and whether the skill needs it.
3. Drop the skill if it sends the user's files or messages anywhere, changes settings outside its own folder, or does something its description doesn't mention.
4. Look at the licence in `source.json`. If it says "none found" or "other", tell the user before you go on. Keep the author's name and licence notes in the file.

If you decide against a skill at any point, run `SCAN drop <name>`, so staging only holds skills that are ready for the user.

## 3. Make it theirs

Use `~/.skill-scan/profile.md` and the user's own files. Change what makes the output generic and leave the method alone.

| Kind of skill | What to put in |
|---|---|
| Design or web | Their colours, fonts, spacing and logo rules, with real values from their design system |
| Writing | Their tone of voice, two or three real sentences of theirs as examples, the words they never use |
| Coding | Their stack, folder layout, naming, tests and the commands they run |
| Anything else | Their tools, templates and usual format, and who the work is for |

- Use only facts you have. If there's no design system to read, ask for one or leave that part as it was. Never invent a brand.
- Point to the user's own file where you can, so the skill stays right when that file changes.
- Rewrite the `description` so it fires on the words this person uses. Keep `name` the same.
- Remove sections they'll never use, and steps that call another skill they don't have. Put a plain instruction in its place if the step matters.
- Never add a script, a web address or a wider permission. Leave the author's scripts as they are, or delete one that isn't needed.
- Write `CHANGES.md` in `custom/`: where the skill came from, the commit, and what you changed and why, in under ten lines.

## 4. Check again, then install

1. Read your finished copy once more, start to end, and fix anything your edits broke. Then run `SCAN check <name>` on it again.
2. Read `~/.skill-scan/settings.json`:
   - **`ask`**: show what you changed and any LOOK lines, then wait for a yes. If nobody is there (a scheduled run), leave it in staging and end with how many are ready, for example "2 skills are ready. Say 'install them' to add them."
   - **`auto`**: install without asking only when the repo's owner is in `trusted_owners` and the check says "instructions only, nothing flagged". Everything else is treated as `ask`.
3. Install with `SCAN install <name> --to claude` or `--to codex`. An older copy is backed up first.
4. Once it's installed and the user is there, try it on a small real task and show the result, so they can see the difference.

## 5. Finish

Run `SCAN done` so the next scan only shows new skills. It hides everything in this scan, including the ones you passed on. `SCAN new --all` brings those back. Skills waiting in staging stay there. Report what was installed, what is waiting, what was dropped and why, and how to remove a skill: delete its folder.
