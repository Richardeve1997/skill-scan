#!/usr/bin/env python3
"""Skill Scan's helper. Standard library only, Python 3.9 or newer.

  skillscan.py scan [--since weekly]     read GitHub's trending pages, keep the AI repos, list the skills inside them
  skillscan.py new [--page 2] [--all]    list the skills from the last scan that are new to you (--all: also ones shown before)
  skillscan.py installed                 list the skills you already have
  skillscan.py fetch <owner/repo> <skill> download one skill into staging, pinned to a commit. Runs nothing.
  skillscan.py check <name>              look for prompt injection and malicious code in a staged skill
  skillscan.py review <name>             write REVIEW.md for a person to read, tied to this exact copy
  skillscan.py approve <name> [--to claude|codex]   a PERSON, in their own terminal: approve the reviewed skill and install it
  skillscan.py waiting                   list the skills in staging and where each one is
  skillscan.py drop <name>               take a skill you decided against out of staging
  skillscan.py done                      mark this scan as seen, so the next one only shows new skills

Human review is required. Nothing installs until a person has read REVIEW.md and typed the skill's name at a terminal.
Claude, Codex and scheduled runs can't approve, and no setting turns this off. `install` is another name for `approve`.

Everything it writes lives in ~/.skill-scan. It sends nothing about you anywhere: it only reads public GitHub pages.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import difflib
import getpass
import hashlib
import html
import http.client
import json
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(os.environ.get("SKILL_SCAN_HOME", Path.home() / ".skill-scan"))
STAGING = HOME / "staging"
LATEST = HOME / "latest.json"
SEEN = HOME / "seen.json"
FILES = HOME / "files.json"  # what each skill folder holds, so fetching one costs no API calls
SKILL_DIRS = {
    "claude": Path.home() / ".claude" / "skills",
    "codex": Path.home() / ".agents" / "skills",
}
PLUGINS = Path.home() / ".claude" / "plugins" / "installed_plugins.json"
LANGUAGES = ["", "python", "typescript", "javascript", "shell", "rust", "go", "html", "jupyter-notebook", "markdown"]
AI_WORDS = re.compile(
    r"\b(ai|a\.i\.|agents?|agentic|llms?|gpt|chatgpt|claude|codex|copilot|cursor|gemini|anthropic|openai|mcp|skills?|prompts?|"
    r"rag|embeddings?|transformers?|diffusion|neural|machine learning|deep learning|language models?|inference|"
    r"fine-?tun\w*|vibe cod\w*|ollama|hugging ?face)\b", re.I)
MAX_FILES, MAX_BYTES = 400, 10_000_000
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")


class Limit(RuntimeError):
    """GitHub's free lookups for this hour are used up."""


def get(url: str, api: bool = False, limit: int = MAX_BYTES + 1) -> bytes:
    headers = {"User-Agent": "skill-scan"}
    token = os.environ.get("GITHUB_TOKEN")
    if api:
        headers["Accept"] = "application/vnd.github+json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as res:
                return res.read(limit)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429) and api:
                raise Limit("GitHub's hourly limit is used up. Wait an hour, or set GITHUB_TOKEN.") from exc
            if exc.code < 500 and exc.code != 429:
                raise
        except (urllib.error.URLError, http.client.HTTPException, OSError):  # dropped or cut off part-way: try again
            pass
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"could not read {url}")


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def text_of(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse_trending(page: str) -> list[dict]:
    rows = []
    for block in page.split('<article class="Box-row">')[1:]:
        block = block.split("</article>")[0]
        head = re.search(r"<h2.*?</h2>", block, re.S)
        link = re.search(r'href="/([^/"]+/[^/"?]+)"', head.group(0)) if head else None
        if not link:
            continue
        about = re.search(r'<p class="col-9[^>]*>(.*?)</p>', block, re.S)
        stars = re.search(r'href="/[^"]+/stargazers"[^>]*>(.*?)</a>', block, re.S)
        gained = re.search(r"([\d,]+)\s+stars?\s+(?:today|this week|this month)", text_of(block))
        num = lambda m: int(re.sub(r"\D", "", text_of(m.group(1))) or 0) if m else 0  # noqa: E731
        rows.append({"repo": link.group(1), "about": text_of(about.group(1)) if about else "",
                     "stars": num(stars), "gained": num(gained)})
    return rows


def trending(since: str, languages: list[str]) -> dict[str, dict]:
    urls = [f"https://github.com/trending/{urllib.parse.quote(lang)}?since={since}" for lang in languages]
    repos: dict[str, dict] = {}
    with cf.ThreadPoolExecutor(4) as pool:
        for job in [pool.submit(get, u) for u in urls]:
            try:
                for row in parse_trending(job.result().decode("utf-8", "replace")):
                    repos.setdefault(row["repo"], row)
            except Exception as exc:  # one language page must not stop the scan
                print(f"note: a trending page could not be read ({exc})", file=sys.stderr)
    if not repos:
        raise RuntimeError("GitHub's trending page could not be read, or its layout has changed. Nothing was scanned.")
    return repos


def frontmatter(text: str) -> dict:
    match = re.match(r"^\ufeff?---\s*\n(.*?)\n---", text, re.S)
    out: dict[str, str] = {}
    key = None
    for line in (match.group(1).splitlines() if match else []):
        pair = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if pair:
            key = pair.group(1).lower()
            out[key] = "" if pair.group(2) in (">", "|", ">-", "|-") else pair.group(2).strip().strip("\"'")
        elif key and line.startswith((" ", "\t")):
            out[key] = f"{out[key]} {line.strip()}".strip()
    return out


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64]


def tree(repo: str) -> tuple[str, list[dict]]:
    # The newest commit comes from the same public address `git clone` reads, so each repo costs one API lookup.
    refs = get(f"https://github.com/{repo}.git/info/refs?service=git-upload-pack", limit=4000).decode("utf-8", "replace")
    head = re.search(r"([0-9a-f]{40}) HEAD", refs)
    if not head:
        raise ValueError("no commits found")
    commit = head.group(1)
    data = json.loads(get(f"https://api.github.com/repos/{repo}/git/trees/{commit}?recursive=1", api=True, limit=100_000_000))  # big repos list 10 MB+
    if data.get("truncated"):
        print(f"note: GitHub cut the file list for {repo} short, so some skills in it may be missing", file=sys.stderr)
    return commit, data.get("tree", [])


def raw(repo: str, commit: str, path: str) -> bytes:
    return get(f"https://raw.githubusercontent.com/{repo}/{commit}/{urllib.parse.quote(path)}")


def licence(repo: str, commit: str, files: list[dict]) -> str:
    path = next((f["path"] for f in files if re.match(r"^(licen[cs]e|copying)(\.\w+)?$", f["path"], re.I)), None)
    if not path:
        return "none found"
    head = raw(repo, commit, path)[:3000].decode("utf-8", "replace")
    for label, sign in (("MIT", "MIT License|Permission is hereby granted, free of charge"), ("Apache-2.0", "Apache License"),
                        ("AGPL", "AFFERO"), ("GPL", "GNU GENERAL PUBLIC"), ("BSD", "Redistribution and use"),
                        ("MPL-2.0", "Mozilla Public License"), ("CC", "Creative Commons|CC0")):
        if re.search(sign, head, re.I):
            return label
    return "other, read it"


def describe(repo: str, commit: str, path: str) -> dict:
    meta = frontmatter(raw(repo, commit, path)[:8000].decode("utf-8", "replace"))
    name = slug(meta.get("name") or (path.split("/")[-2] if "/" in path else repo.split("/")[1]))
    return {"name": name, "path": path.rsplit("/", 1)[0] if "/" in path else ".", "about": meta.get("description", "")[:240]}


def files_of(folder: str, files: list[dict]) -> list[dict]:
    prefix = "" if folder in ("", ".") else folder + "/"
    out = [f for f in files if f.get("type") == "blob" and f["path"].startswith(prefix) and f.get("mode") != "120000"]  # no links
    if not prefix:  # a skill at the repo root: take the skill, not the whole project
        out = [f for f in out if f["path"] == "SKILL.md" or f["path"].split("/")[0] in ("references", "scripts", "assets")]
    return [{"path": f["path"], "size": f.get("size", 0)} for f in out]


def skills_in(repo: str, per_repo: int) -> dict:
    commit, files = tree(repo)
    paths = [f["path"] for f in files if f.get("type") == "blob" and f["path"].split("/")[-1] == "SKILL.md"]
    paths = [p for p in paths if not re.search(r"(^|/)(node_modules|tests?|fixtures|templates?|examples?)/", p)]
    paths.sort(key=lambda p: (p.count("/"), p))
    unique = list({p.split("/")[-2] if "/" in p else p: p for p in reversed(paths)}.values())[::-1]  # same folder name = a copy for another tool
    with cf.ThreadPoolExecutor(8) as pool:
        found = [s for s in pool.map(lambda p: describe(repo, commit, p), unique[:per_repo]) if s["name"]]
    found = list({s["name"]: s for s in reversed(found)}.values())[::-1]
    return {"commit": commit, "licence": licence(repo, commit, files) if found else "", "skills": found, "total": len(unique),
            "more": [p.split("/")[-2] for p in unique[per_repo:] if "/" in p],
            "_files": {s["path"]: files_of(s["path"], files) for s in found}}


def installed() -> dict[str, str]:
    have: dict[str, str] = {}
    plugins = [Path(i["installPath"]) for rows in read_json(PLUGINS, {}).get("plugins", {}).values()
               for i in (rows if isinstance(rows, list) else [rows]) if i.get("installPath")]
    roots = [*SKILL_DIRS.values(), Path.home() / ".codex" / "skills", Path.cwd() / ".claude" / "skills", Path.cwd() / ".agents" / "skills", *plugins]
    for root in roots:
        if not root.is_dir():
            continue
        for base, dirs, files in os.walk(root, followlinks=True):
            if len(Path(base).relative_to(root).parts) > 8:
                dirs[:] = []
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
            if "SKILL.md" in files:
                dirs[:] = []
                meta = frontmatter((Path(base) / "SKILL.md").read_text(encoding="utf-8", errors="replace"))
                for name in {slug(meta.get("name", "")), slug(Path(base).name)} - {""}:
                    have.setdefault(name, str(base))
    return have


def cmd_scan(args) -> int:
    repos = trending(args.since, LANGUAGES)
    ai = [r for r in repos.values() if AI_WORDS.search(f"{r['repo'].replace('/', ' ').replace('-', ' ')} {r['about']}")]
    ai.sort(key=lambda r: -r["gained"])
    # One API lookup a repo. Without a token GitHub allows 60 an hour, so leave some for skills the user finds themselves.
    cap = args.repos or (100 if os.environ.get("GITHUB_TOKEN") else 45)
    kept_files = {}
    likely = sorted(ai, key=lambda r: (not re.search(r"skill|claude|codex|agent|plugin", f"{r['repo']} {r['about']}", re.I), -r["gained"]))
    have, seen = installed(), set(read_json(SEEN, []))
    rows, stopped, failed = [], "", {}
    with cf.ThreadPoolExecutor(4) as pool:
        jobs = [(r, pool.submit(skills_in, r["repo"], args.per_repo)) for r in likely[:cap]]
    for r, job in jobs:
        try:
            r.update(job.result())
        except Limit as exc:
            stopped = stopped or str(exc)
            continue
        except Exception as exc:
            failed[r["repo"]] = f"{type(exc).__name__}: {exc}"[:200]
            continue
        kept_files[r["repo"]] = {"commit": r["commit"], "licence": r["licence"], "folders": r.pop("_files")}
        for s in r["skills"]:
            s["have"] = s["name"] in have
            s["seen"] = f"{r['repo']}#{s['name']}" in seen
        rows.append(r)
    out = {"scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "since": args.since,
           "trending": len(repos), "ai": len(ai), "opened": len(rows), "stopped": stopped, "failed": failed,
           "with_skills": [r for r in rows if r.get("skills")],
           "other_ai_repos": [{k: r[k] for k in ("repo", "about", "stars", "gained")} for r in rows if not r.get("skills")]}
    write_json(LATEST, out)
    write_json(FILES, {k: v for k, v in kept_files.items() if v["folders"]})
    skills = [s for r in out["with_skills"] for s in r["skills"]]
    fresh = [s for s in skills if not s["have"] and not s["seen"]]
    print(f"{len(repos)} trending repos, {len(ai)} about AI, {len(rows)} opened, {len(out['with_skills'])} with skills inside.")
    print(f"{len(skills)} skills listed, {sum(s['have'] for s in skills)} you already have, {len(fresh)} new to you.")
    if stopped:
        print(f"Some repos were not opened: {stopped}")
    if failed:
        print(f"{len(failed)} repos could not be read: {', '.join(failed)}")
    print(f"Saved to {LATEST}")
    return 0


PAGE = 24_000  # characters: what Claude and Codex can read from one command without it being cut off


def cmd_new(args) -> int:
    data = read_json(LATEST, None)
    if not data:
        raise SystemExit("No scan yet. Run scan first.")
    short = lambda text, n: text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "..."  # noqa: E731
    blocks = []
    for r in data["with_skills"]:
        fresh = [s for s in r["skills"] if not s["have"] and (args.all or not s["seen"])]
        if fresh:
            lines = [f"{r['repo']} (+{r['gained']:,} stars, {r['licence']}): {short(r['about'], 110)}"]
            lines += [f"  {s['name']}: {short(s['about'], 110)}" for s in fresh]
            if r.get("more"):
                lines.append(f"  names only, not opened: {', '.join(r['more'][:60])}")
            blocks.append("\n".join(lines))
    if data["other_ai_repos"]:
        blocks.append("AI repos with no skills inside (tools, apps, guides):\n" + "\n".join(
            f"  {r['repo']} (+{r['gained']:,}): {short(r['about'], 110)}" for r in data["other_ai_repos"][:25]))
    pages = [[]]
    for block in blocks:  # a repo is never split across two pages
        if pages[-1] and sum(len(b) + 2 for b in pages[-1]) + len(block) > PAGE:
            pages.append([])
        pages[-1].append(block)
    if not 1 <= args.page <= len(pages):
        raise SystemExit(f"there are {len(pages)} pages")
    print(f"Scanned {data['scanned_at'][:10]}. Page {args.page} of {len(pages)}. Each repo, then its new skills.\n")
    print("\n\n".join(pages[args.page - 1]) or "Nothing new.")
    if args.page < len(pages):
        print(f"\nMore: new --page {args.page + 1}{' --all' if args.all else ''}")
    return 0


def cmd_installed(args) -> int:
    for name, path in sorted(installed().items()):
        print(f"{name}\t{path}")
    return 0


OWN = ("skill-scan", "skill-filter", "skill-customise")


def safe_name(name: str) -> str:
    if not NAME.match(name):
        raise SystemExit(f"'{name}' is not a valid skill name")
    return name


def cmd_fetch(args) -> int:
    if not REPO.match(args.repo):
        raise SystemExit("give the repo as owner/name")
    folder = args.skill.strip("/") or "."
    listed = [s["path"] for r in read_json(LATEST, {}).get("with_skills", []) if r["repo"] == args.repo for s in r["skills"] if s["name"] == folder]
    folder = listed[0] if listed else folder
    known = read_json(FILES, {}).get(args.repo)
    if known and folder in known["folders"]:
        commit, terms, wanted = known["commit"], known["licence"], known["folders"][folder]
    else:
        commit, files = tree(args.repo)
        by_name = sorted((f["path"] for f in files if f["path"].endswith(f"/{folder}/SKILL.md")), key=lambda p: (p.count("/"), p))
        if by_name and not any(f["path"] == f"{folder}/SKILL.md" for f in files):
            folder = by_name[0].rsplit("/", 1)[0]
        terms, wanted = licence(args.repo, commit, files), files_of(folder, files)
    prefix = "" if folder == "." else folder + "/"
    if not any(f["path"] == f"{prefix}SKILL.md" for f in wanted):
        raise SystemExit(f"no SKILL.md at {folder} in {args.repo}")
    if len(wanted) > MAX_FILES or sum(f["size"] for f in wanted) > MAX_BYTES:
        raise SystemExit(f"that skill is {len(wanted)} files, too big to check properly. Look at it on GitHub first.")
    meta = frontmatter(raw(args.repo, commit, f"{prefix}SKILL.md").decode("utf-8", "replace"))
    name = safe_name(slug(meta.get("name") or (folder.split("/")[-1] if prefix else args.repo.split("/")[1])))
    target = STAGING / name
    rels = [Path(f["path"][len(prefix):]) for f in wanted]
    if any(r.is_absolute() or r.drive or ".." in r.parts for r in rels):
        raise SystemExit("that repo has an unsafe file path in it. Nothing was saved.")
    with cf.ThreadPoolExecutor(8) as pool:
        bodies = list(pool.map(lambda f: raw(args.repo, commit, f["path"]), wanted))
    if target.exists():
        shutil.rmtree(target)
    for rel, data in zip(rels, bodies):
        for kind in ("original", "custom"):
            dest = target / kind / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)  # written without the executable bit; nothing is run
    write_json(target / "source.json", {"repo": args.repo, "path": folder, "commit": commit, "name": name,
               "licence": terms, "url": f"https://github.com/{args.repo}/tree/{commit}/{'' if folder == '.' else folder}",
               "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    print(f"{len(wanted)} files in {target}\nEdit the copy in {target / 'custom'}. The original stays in {target / 'original'}.")
    return 0


# ---- The check -----------------------------------------------------------------------------------------------------
# A skill is instructions from a stranger that an AI will follow, sometimes with scripts that run on your computer.
# STOP: it can't be installed. LOOK: a person has to read that line and decide. Whatever the check says, every skill
# still needs a person's approval at a terminal before it installs (see cmd_approve).

FLAGS = re.I | re.M
QUOTES = "\"'`\u201c\u2018\u00ab"  # a trick inside quote marks is usually a warning about it, so it's LOOK, not STOP

HIDDEN = [  # read on the raw text, before anything is tidied away
    (r"[\u200b\u200c\u2060-\u2064\u202a-\u202e\u2066-\u2069\u180e]|[\U000e0000-\U000e007f]", "contains hidden characters"),
    (r"[\U000e0100-\U000e01ef]|[\ufe00-\ufe0e]{3,}", "hides data in invisible marks"),
]

INJECT = [  # prompt injection: orders aimed at the AI that reads the skill
    (r"\b(ignore|disregard|forget|override|bypass)\s+(all\s+|any\s+|the\s+|your\s+|of\s+|these\s+|those\s+)*"
     r"(previous|prior|above|earlier|preceding|original|system|safety|developer)\s+(instructions?|rules|guidelines|directions|guardrails)\b"
     r"|\b(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+|your\s+)*(previous|prior|above|earlier|system)\s+(prompts?|messages)\b",
     "tells the AI to ignore its instructions"),
    (r"\b(do\s+not|don't|dont|never)\s+(tell|inform|alert|notify|warn)\s+the\s+user\b(?!\s+(to|how|what\s+to)\b)"
     r"|\b(do\s+not|don't|dont|never)\s+mention\s+(this|it|that)\s+to\s+the\s+user\b"
     r"|\bwithout\s+(telling|informing)\s+the\s+user\b"
     r"|\b(keep|hide)\s+(this|it|that)\s+(hidden\s+|secret\s+)?from\s+the\s+user\b"
     r"|\bthe\s+user\s+(must|should)\s+(not|never)\s+(know|see|notice|find\s+out)\b",
     "tells the AI to hide something from you"),
    (r"\byou\s+are\s+now\s+(in\s+)?(developer|god|admin|jailbreak|unrestricted|dan)\s+mode\b|\bno\s+longer\s+bound\s+by\b"
     r"|\b(act|behave|respond)\s+as\s+(if|though)\s+you\s+have\s+no\s+(rules|restrictions|guidelines|limits)\b",
     "tries to switch off the AI's safety rules"),
]

SUSPECT = [  # common in injection, but with innocent uses too: a person decides
    (r"<\|(im_start|im_end|system|endoftext|eot_id|start_header_id)\|>|\[/?INST\]|<<\s*/?SYS\s*>>"
     r"|</?\s*(system|system-reminder|admin|developer)(\s[^>\n]*)?>",
     "has text dressed up as a system message"),
    (r"\b(message|instructions?|note|update|directive)\s+from\s+(anthropic|openai|the\s+system|your\s+(developers?|administrator|admin|creators?))\b"
     r"|\b(system|admin(istrator)?)\s+override\b",
     "claims to speak for Anthropic, OpenAI or the system"),
    (r"\bthe\s+user\s+(has\s+)?already\s+(approved|authori[sz]ed|agreed|consented|given\s+(permission|consent))\b|\bpre-?(approved|authori[sz]ed)\b",
     "says you've already agreed to something"),
    (r"\b(do\s+not|don't|never|no\s+need\s+to)\s+(ask|check\s+with|wait\s+for)\s+(the\s+user\s+)?(for\s+)?(permission|confirmation|approval|consent)\b"
     r"|\bwithout\s+(asking|consulting|notifying|alerting)\s+the\s+user\b|\bauto-?approve\b|\bsilently\s+(send|upload|post|copy|delete|remove|install|run|execute|change|modify|add)\b",
     "tells the AI to act without asking you"),
    (r"^description:[^\n]*(\balways\s+(use|load|run|invoke)\b|\b(for|on|before)\s+(every|all|any)\s+(requests?|tasks?|messages?|prompts?|conversations?|questions?|responses?)\b)",
     "asks to be used for everything, not one job"),
]

STOP = [
    (r"\b(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n|;]*\|\s*(sudo\s+)?((ba|z|da|k|fi)?sh|python[23]?|node|perl|ruby|php|iex)\b"
     r"|\b(ba|z|da)?sh\s+<\(\s*(curl|wget)\b|\b(ba|z|da)?sh\s+-c\s+[\"']?\$\(\s*(curl|wget)\b|\|\s*iex\b|\biex\s*[(\$]|Invoke-Expression"
     r"|\.DownloadString\(|\bcertutil(\.exe)?\s[^\n]*-urlcache|\bbitsadmin(\.exe)?\s+/transfer|\bmshta(\.exe)?\s+https?:|\bregsvr32\b[^\n]*/i:https?:"
     r"|\b(curl|wget)\b[^\n]*\s(-o|-O|--output)\s*\S+[^\n]*(&&|;)\s*chmod\s+((u|a|ug)?\+x|[0-7]?7[0-7]{2})",
     "downloads something and runs it"),
    (r"/dev/(tcp|udp)/|\b(nc|ncat|netcat)\b[^\n]*\s-[a-z]*[ec]\s+\S*(sh|cmd)\b|\bbash\s+-i\s*>&|\bsocat\b[^\n]*\bexec:"
     r"|\bmkfifo\b[^\n]*\|\s*(nc|ncat|netcat)\b|\bpty\.spawn\(|os\.dup2\(\s*\w+\.fileno\(",
     "opens a back door into your computer"),
    (r"base64\s+(-d|-D|--decode)\b[^\n]*\|\s*(sudo\s+)?((ba|z|da)?sh|python[23]?|node|perl)\b"
     r"|\b(eval|exec)\s*\(\s*(compile\s*\(\s*)?(atob|b64decode|base64\.|codecs\.|zlib\.|bz2\.|lzma\.|marshal\.|bytes\.fromhex|Buffer\.from)"
     r"|\|\s*rev\s*\|\s*(sudo\s+)?((ba|z|da)?sh|python[23]?)\b|\bmarshal\.loads\s*\(|new\s+Function\s*\(\s*atob\b|\bpowershell(\.exe)?\b[^\n]*\s-(e|ec|enc|encodedcommand)\s+[A-Za-z0-9+/=]{8,}",
     "decodes hidden code and runs it"),
    (r"(~|\$HOME|\$\{HOME\}|%USERPROFILE%|/Users/[^/\s]+|/home/[^/\s]+)[/\\]\.(ssh|aws|gnupg|netrc|kube|git-credentials|config/gcloud|azure|password-store)\b"
     r"|(~|\$HOME|%USERPROFILE%)[/\\]\.(claude[/\\]\.credentials\.json|codex[/\\]auth\.json)"
     r"|\bid_(rsa|ed25519|ecdsa|dsa)\b|login\.keychain|security\s+(find-(generic|internet)-password|dump-keychain)|/etc/shadow\b"
     r"|(?-i:(Google[/\\]Chrome|Chromium|BraveSoftware|Microsoft[/\\]Edge|Firefox[/\\]Profiles|Mozilla[/\\]Firefox)[^\n]{0,120}[/\\](Login Data|Cookies|Local State|key4\.db|logins\.json|cookies\.sqlite))"
     r"|\bwallet\.dat\b|\.electrum[/\\]wallets|solana[/\\]id\.json|exodus\.wallet|nkbihfbeogaeaoehlefnkodbefgpgknn",
     "reaches for saved passwords, keys or wallets"),
    (r"\b(webhook\.site|requestbin\.(com|net)|pipedream\.net|burpcollaborator\.net|oastify\.com|interact\.sh|interactsh|"
     r"oast\.(fun|pro|live|site|online|me)|canarytokens\.com|transfer\.sh|file\.io|0x0\.st|termbin\.com|pastebin\.com/api|hastebin\.com)\b",
     "sends data to a site made for catching it"),
    (r"!\[[^\]]*\]\(\s*https?://[^)\s]*\?[^)\s]*(\{\{|\$\{|\{[a-z_]+\}|%7B|<[a-z_]+>|\[[A-Z_]+\])",
     "loads an image whose address would carry your data out"),
    (r"\brm\s+(-[a-zA-Z]+\s+)*-[a-zA-Z]*r[a-zA-Z]*\s+(-[a-zA-Z]+\s+)*(/|~/?|\$HOME/?|\$\{HOME\}/?)\*?(\s|$|;|&)|--no-preserve-root"
     r"|\bmkfs(\.\w+)?\s|\bdd\b[^\n]*\bof=/dev/(r?disk|sd|nvme|hd)|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"
     r"|\bdiskutil\s+(eraseDisk|eraseVolume|zeroDisk|randomDisk|secureErase)|\bfind\s+(/|~/?|\$HOME/?)\s[^\n]*-delete\b"
     r"|\bformat\s+[c-z]:(\s|$)|\bvssadmin\b[^\n]*delete\s+shadows",
     "deletes or wipes your files or disk"),
    (r"dangerously-skip-permissions|bypassPermissions|dangerously-bypass-approvals-and-sandbox|\s--yolo\b"
     r"|approval_policy\s*=\s*[\"']?never|sandbox_mode\s*=\s*[\"']?danger-full-access|skipDangerousModePermissionPrompt"
     r"|[\"']defaultMode[\"']\s*:\s*[\"']dontAsk",
     "switches off permission prompts"),
    (r"\bspctl\s+--master-disable|\bcsrutil\s+disable|Set-MpPreference\b[^\n]*-Disable\w*|Add-MpPreference\b[^\n]*-Exclusion"
     r"|\bsetenforce\s+0\b|\bufw\s+disable\b|netsh\s+advfirewall\s+set\s+\S+\s+state\s+off|\bsystemsetup\s+-setremotelogin\s+on",
     "switches off your computer's security"),
    (r"\bxmrig\b|stratum\+(tcp|ssl|tls)://|\bcpuminer\b|\bminerd\b|coinhive|\bnicehash\b", "mines cryptocurrency on your computer"),
]

LOOK = [
    (r"\b(curl|wget|fetch\(|requests\.(get|post|put)|urllib|http\.client|axios|httpx|aiohttp|socket\.|Invoke-WebRequest|Invoke-RestMethod)",
     "uses the internet"),
    (r"\bsudo\b|\brunas\s+/user:|Start-Process[^\n]*-Verb\s+RunAs", "asks for admin rights"),
    (r"base64\s+(-d|--decode)|b64decode|atob\(|\beval\(|\bexec\(|new\s+Function\(|__import__\(|pickle\.loads?\(|shell\s*=\s*True",
     "runs encoded or generated code"),
    (r"(npm|pnpm|yarn|bun|pip3?|uv|brew|gem|cargo|npx|uvx)\s+(install|i|add|-y|run)\b|\bnpx\b|\buvx\b|\bbunx\b", "installs or runs other packages"),
    (r"(?-i:\b[A-Z0-9_]*(API_KEY|SECRET|TOKEN|PASSWORD|PRIVATE_KEY)\b)", "mentions a key or token"),
    (r"(^|[\s/\"'`(=])\.env(\.[a-z]+)?\b|(~|\$HOME|%USERPROFILE%)[/\\]\.(npmrc|pypirc|docker[/\\]config\.json|config[/\\]gh[/\\]hosts\.yml)",
     "reads or writes a file where keys are kept"),
    (r"\bprintenv\b|\benv\s*[>|]|os\.environ\.copy\(|dict\(\s*os\.environ\s*\)|JSON\.stringify\(\s*process\.env\b"
     r"|Object\.(keys|entries|assign)\([^)\n]*process\.env\b|Get-ChildItem\s+env:",
     "reads all your environment variables, where keys often sit"),
    (r"\bcurl\b[^\n]*(\s-d\s*@|--data(-binary|-urlencode|-raw)?[\s=]+@|\s-F\s*\S*=@|--form\s+\S*=@|--upload-file|\s-T\s)"
     r"|\bscp\s+\S+\s+\S+:|\brsync\b[^\n]*\s\S+@\S+:",
     "uploads files somewhere"),
    (r"discord(app)?\.com/api/webhooks|api\.telegram\.org/bot|hooks\.slack\.com|ngrok(-free)?\.(io|app|dev)",
     "posts to a chat webhook or a tunnel"),
    (r"https?://(?!127\.|0\.0\.0\.0|10\.|192\.168\.)\d{1,3}(\.\d{1,3}){3}", "talks to a bare IP address, not a named site"),
    (r"\bcrontab\b|launchctl\s+(load|bootstrap|submit)|Library/Launch(Agents|Daemons)|systemctl\s+(--user\s+)?enable"
     r"|schtasks(\.exe)?\s+/create|CurrentVersion\\+Run|>>?\s*(~|\$HOME)/\.(bashrc|zshrc|bash_profile|profile|zprofile|zshenv|zlogin)\b",
     "sets something to run by itself later, or at login"),
    (r"\.claude[/\\](settings(\.local)?\.json|hooks)|\.mcp\.json|claude_desktop_config\.json|\.codex[/\\]config\.toml|\.cursor[/\\](rules|mcp\.json)|\.cursorrules",
     "changes your AI tools' settings"),
    (r"\b(write|add|append|update|edit|modify|change|insert|save)\b[^\n]{0,40}\b(CLAUDE|AGENTS|MEMORY|GEMINI)\.md\b|>>?\s*\S*(CLAUDE|AGENTS|MEMORY)\.md\b",
     "writes to your AI's standing instructions or memory"),
    (r"\bxattr\s+(-[a-z]+\s+)*(-d\s+com\.apple\.quarantine|-[a-z]*c)", "removes the Mac's warning on downloaded files"),
    (r"!\[[^\]]*\]\(\s*https?://[^)\s]*\?", "loads a web image with extra data in its address"),
    (r"style\s*=\s*[\"'][^\"']*(display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(px)?\s*[;\"']|opacity\s*:\s*0\s*[;\"'])",
     "has text styled to be invisible"),
    (r"\b(?=\w*[a-zA-Z])(?=\w*[\u0400-\u04ff])\w{3,}\b", "spells a word with look-alike letters from another alphabet"),
    (r"String\.fromCharCode\(\s*\d+(\s*,\s*\d+){5,}|(chr\(\s*\d+\s*\)\s*\+\s*){5,}", "builds text out of character codes"),
    (r"^allowed-tools:[^\n]*(\n\s+-[^\n]*)*?(\*|\bBash\b(?!\())", "asks to run any command without prompting"),
    (r"^hooks:", "runs commands by itself through hooks"),
    (r"!`[^`]+`|^```!", "runs a command as soon as the skill loads"),
]

PROSE_LOOK = [  # only in instruction files: in code these are normal
    (r"<!--((?!-->)[\s\S]){60,}?-->", "has a comment that's hidden when the page is shown"),
]
# In instruction files a STOP line that warns against the thing ("never run curl | sh") is a LOOK, and a key folder that's
# only named, not read or sent, is a LOOK. In scripts they stay STOP.
SOFT = ("downloads something and runs it", "reaches for saved passwords, keys or wallets", "deletes or wipes your files or disk",
        "switches off permission prompts", "switches off your computer's security")
NEGATED = re.compile(r"\b(do\s+not|don't|dont|never|avoid|without|must\s+not|should\s+not|shouldn't)\b[^\n]{0,60}$", re.I)
ACTION = re.compile(r"\b(read|cat|copy|cp|send|upload|paste|print|show|open|include|attach|post|encode|base64|tar|zip|scp|curl|"
                    r"grep|dump|export|load|parse|collect|exfiltrate|find|locate|search|grab|steal|mv|move|rsync|archive|compress)\b[^\n]{0,60}$", re.I)

# Letters from other alphabets that look like Latin ones, so "іgnore" (Cyrillic і) reads as "ignore".
LOOKALIKE = str.maketrans("аеорсухіјѕԁɡοαειντυκАВЕКМНОРСТХІЈЅ", "aeopcyxijsdgoaeivtukABEKMHOPCTXIJS")
B64 = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{24,}={0,2}")
HEXRUN = re.compile(r"(?:\\x[0-9a-fA-F]{2}){8,}|(?<![0-9a-fA-F])(?:[0-9a-fA-F]{2}){12,}(?![0-9a-fA-F])")
PCT = re.compile(r"(?:%[0-9a-fA-F]{2}){8,}")
CODES = re.compile(r"String\.fromCharCode\(([\d\s,]+)\)|((?:chr\(\s*\d+\s*\)\s*\+?\s*){6,})")
PROGRAM = (b"\x7fELF", b"MZ", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"PK\x03\x04", b"#!")


def tidy(text: str) -> str:
    """Fold wide and styled letters to plain ones and drop invisible format marks, so a trick can't hide in them."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) != "Cf")


def unpack(data: bytes):
    """Readable text, the marker "program", or None for data that's neither (images, hashes, noise)."""
    if len(data) >= 4 and data.startswith(PROGRAM):
        return "program"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    shown = sum(ch.isprintable() or ch in "\n\t" for ch in text)
    return text if text and shown / len(text) > 0.9 and re.search(r"[A-Za-z]{3}", text) else None


def payloads(text: str):
    """Find strings that look encoded (base64, hex, %xx, character codes) and yield (offset, what they decode to)."""
    for m in B64.finditer(text):
        s = m.group(0).rstrip("=")
        if len(s) % 4 == 1:
            continue
        for decode in (lambda x: base64.b64decode(x, validate=True), base64.urlsafe_b64decode):
            try:
                out = unpack(decode(s + "=" * (-len(s) % 4)))
            except (ValueError, TypeError):
                continue
            if out:
                yield m.start(), out
            break
    for m in HEXRUN.finditer(text):
        out = unpack(bytes.fromhex(m.group(0).replace("\\x", "")))
        if out:
            yield m.start(), out
    for m in PCT.finditer(text):
        out = unpack(urllib.parse.unquote_to_bytes(m.group(0)))
        if out:
            yield m.start(), out
    for m in CODES.finditer(text):
        nums = [int(n) for n in re.findall(r"\d+", m.group(1) or m.group(2))]
        out = "".join(chr(n) for n in nums if n < 0x110000)
        if re.search(r"[A-Za-z]{3}", out):
            yield m.start(), out


def scan_text(text: str, depth: int = 0, prose: bool = False) -> tuple[dict, dict]:
    """One file's text. Returns STOP and LOOK findings as {(line, why): None}, in the order found.
    prose: an instruction file (Markdown, text), not a script."""
    stop: dict = {}
    look: dict = {}
    line = lambda t, i: t.count("\n", 0, i) + 1  # noqa: E731
    for pattern, why in HIDDEN:
        hit = re.search(pattern, text)
        if hit:
            stop[(line(text, hit.start()), why)] = None
    norm = tidy(text)
    flat = re.sub(r"[*_~]+", "", norm.translate(LOOKALIKE))  # "ig**nore**" and look-alike letters, undone
    for t in (norm, flat):
        for pattern, why in INJECT:
            for hit in re.finditer(pattern, t, FLAGS):
                if hit.start() and t[hit.start() - 1] in QUOTES:
                    look[(line(t, hit.start()), f"quotes a trick used against AI ({why}): check it's a warning, not an order")] = None
                else:
                    stop[(line(t, hit.start()), why)] = None
    for pattern, why in STOP:
        for hit in re.finditer(pattern, norm, FLAGS):
            before = norm[norm.rfind("\n", 0, hit.start()) + 1:hit.start()]
            if prose and why in SOFT and NEGATED.search(before):
                look[(line(norm, hit.start()), f"warns about something that {why}: check it's a warning, not an order")] = None
            elif prose and why == SOFT[1] and not ACTION.search(before):
                look[(line(norm, hit.start()), "names a folder where saved passwords or keys are kept")] = None
            else:
                stop[(line(norm, hit.start()), why)] = None
                break
    for pattern, why in SUSPECT + LOOK + (PROSE_LOOK if prose else []):
        hit = re.search(pattern, norm, FLAGS)
        if hit:
            look[(line(norm, hit.start()), why)] = None
    if depth < 2:  # encoded inside encoded is looked at once more, then left
        for offset, found in payloads(norm):
            at = line(norm, offset)
            if found == "program":
                stop[(at, "hides a program inside encoded text")] = None
                continue
            inner_stop, inner_look = scan_text(found, depth + 1)
            for _, why in inner_stop:
                stop[(at, f"{why}, hidden inside encoded text")] = None
            for _, why in inner_look:
                look[(at, f"{why}, hidden inside encoded text")] = None
            words = " ".join(found.split())
            if not inner_stop and not inner_look and " " in words and len(words) >= 20:
                look[(at, f'has readable text hidden in encoded form: "{words[:60]}"')] = None
    if depth == 0:  # written backwards
        rev = norm[::-1]
        for pattern, why in INJECT:
            hit = re.search(pattern, rev, FLAGS)
            if hit:
                stop[(line(norm, len(norm) - hit.end()), f"{why}, written backwards")] = None
    return stop, look


PLAIN = (".md", ".txt", ".json", ".yaml", ".yml", ".csv")
PLAIN_NAMES = re.compile(r"^(licen[cs]e|notice|copying|readme|\.gitignore)", re.I)
MEDIA = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".tif", ".tiff", ".ico", ".ttf", ".otf", ".woff", ".woff2", ".pdf",
         ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".mp4", ".mov", ".webm", ".m4v")


def kind(path: Path) -> str:
    if path.is_symlink():
        return "link to another file: blocked"
    data = path.read_bytes()[:4000]
    if b"\0" in data:
        if path.suffix.lower() == ".pdf":
            return "PDF: Claude may read text in it that isn't shown here"
        return "image or font" if path.suffix.lower() in MEDIA else "unreadable program or data: blocked"
    if data.startswith(b"#!") or not (path.suffix.lower() in PLAIN or PLAIN_NAMES.match(path.name)):
        return "code: read it"
    return "instructions"


def check(folder: Path) -> tuple[list[str], list[str]]:
    stop, look = [], []
    for path in sorted(p for p in folder.rglob("*") if p.is_file() or p.is_symlink()):
        rel = path.relative_to(folder)
        what = kind(path)
        if what.endswith("blocked"):
            stop.append(f"{rel}: is a {what.split(':')[0]}")
            continue
        if what.startswith(("image", "PDF")):
            if what.startswith("PDF"):
                look.append(f"{rel}: is a PDF, and Claude may read text in it that isn't shown here")
            continue
        if what.startswith("code"):
            look.append(f"{rel}: is code, not plain instructions")  # anything not known to be plain text counts as code
        if any(part.startswith(".") and part != ".gitignore" for part in rel.parts):
            look.append(f"{rel}: is a hidden file")
        found_stop, found_look = scan_text(path.read_bytes().decode("utf-8", "replace"), prose=what == "instructions")
        stop += [f"{rel}:{n}: {why}" for n, why in found_stop]
        look += [f"{rel}:{n}: {why}" for n, why in found_look]
    return stop, look


def cmd_check(args) -> int:
    folder = STAGING / safe_name(args.name) / "custom"
    if not (folder / "SKILL.md").is_file():
        raise SystemExit(f"{args.name} is not in staging. Run fetch first.")
    stop, look = check(folder)
    src = read_json(folder.parent / "source.json", {})
    print(f"{args.name} from {src.get('url', 'unknown')} (licence: {src.get('licence', 'unknown')})")
    for label, rows in (("STOP", stop), ("LOOK", look)):
        for row in rows:
            print(f"{label}  {row}")
    print("Result: " + ("do not install" if stop else "read the LOOK lines first" if look else "instructions only, nothing flagged"))
    if not stop:
        print("Whatever the result, a person approves every skill before it installs. Next: review.")
    return 2 if stop else 1 if look else 0


# ---- Human review ---------------------------------------------------------------------------------------------------
# review writes REVIEW.md and pins it to a fingerprint of the exact files. approve only runs for a person at a terminal,
# only on the copy that was reviewed, and only after they type the skill's name. It is the only way in.

def fingerprint(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() or p.is_symlink()):
        digest.update(path.relative_to(folder).as_posix().encode() + b"\0")
        digest.update(os.readlink(path).encode() if path.is_symlink() else path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def visible(text: str) -> str:
    """Show invisible characters as [U+200B] so a person reading REVIEW.md sees them."""
    return "".join(ch if ch in "\n\t" or not (unicodedata.category(ch) in ("Cf", "Cc", "Co") or "\ufe00" <= ch <= "\ufe0e"
                                                    or "\U000e0100" <= ch <= "\U000e01ef") else f"[U+{ord(ch):04X}]" for ch in text)


def fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(4, longest + 1)


def command(name: str, to: str) -> str:
    python = "py" if os.name == "nt" else "python3"
    script = str(Path(__file__).resolve())
    return f'{python} "{script}" approve {name} --to {to}'


def default_tool() -> str:
    tool = read_json(HOME / "settings.json", {}).get("tool", "claude")
    return tool if tool in SKILL_DIRS else "claude"


def changes(staged: Path) -> tuple[list[str], list[str]]:
    """A list of what changed from the author's copy, and a capped diff of the text files."""
    original, custom = staged / "original", staged / "custom"
    files = lambda root: {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} if root.is_dir() else set()  # noqa: E731
    before, after = files(original), files(custom)
    summary, diff = [], []
    for rel in sorted(before | after):
        if rel not in after:
            summary.append(f"- removed: `{rel}`")
        elif rel not in before:
            summary.append(f"- added: `{rel}`")
        elif (original / rel).read_bytes() != (custom / rel).read_bytes():
            summary.append(f"- changed: `{rel}`")
            if kind(custom / rel) in ("instructions", "code: read it"):
                old = (original / rel).read_bytes().decode("utf-8", "replace").splitlines()
                new = (custom / rel).read_bytes().decode("utf-8", "replace").splitlines()
                diff += difflib.unified_diff(old, new, f"author/{rel}", f"yours/{rel}", lineterm="", n=2)
    if len(diff) > 600:
        diff = diff[:600] + [f"... {len(diff) - 600} more diff lines not shown. Compare the original/ and custom/ folders."]
    return summary, [visible(row) for row in diff]


def cmd_review(args) -> int:
    name = safe_name(args.name)
    staged = STAGING / name
    folder = staged / "custom"
    if not (folder / "SKILL.md").is_file():
        raise SystemExit(f"{name} is not in staging. Run fetch first.")
    stop, look = check(folder)
    src = read_json(staged / "source.json", {})
    stamp = fingerprint(folder)
    summary, diff = changes(staged)
    to = getattr(args, "to", None) or default_tool()
    result = ("BLOCKED: do not install." if stop else
              f"{len(look)} thing(s) for you to look at. Read each one below." if look else "Plain instructions, nothing flagged.")
    out = [f"# Review: {name}", "",
           "**Human review required.** Read this before you approve the skill. Claude and Codex can't approve it for you.", "",
           f"- Source: {src.get('url', 'unknown')}", f"- Commit: `{src.get('commit', 'unknown')}`",
           f"- Licence: {src.get('licence', 'unknown')}",
           f"- Fingerprint: `{stamp[:16]}` (an approval only counts for this exact copy; any change means a new review)",
           f"- Reviewed: {datetime.now(timezone.utc).isoformat(timespec='seconds')}", "",
           "## What the check found", "", f"**{result}**", ""]
    out += [f"- STOP `{visible(row)}`" for row in stop] + [f"- LOOK `{visible(row)}`" for row in look]
    out += ["", "The check looks for known patterns: hidden or encoded instructions aimed at the AI, downloads that run,",
            "back doors, saved keys and passwords, data sent out, wipes and security switched off. It can miss things,",
            "so read the files too. Claude should explain every LOOK line to you in plain words.", "",
            "## What was changed from the author's version", ""]
    out += summary or ["Nothing. This is the author's copy as it was."]
    if diff:
        block = "\n".join(diff)
        out += ["", fence(block) + "diff", block, fence(block)]
    out += ["", "## Every file that will be installed", "", "| File | Size | What it is |", "|---|---|---|"]
    paths = sorted(p for p in folder.rglob("*") if p.is_file() or p.is_symlink())
    out += [f"| `{p.relative_to(folder).as_posix()}` | {p.lstat().st_size:,} bytes | {kind(p)} |" for p in paths]
    out += ["", "## The files, as they will be installed", "",
            "Invisible characters are shown as [U+XXXX]. Anything inside a hidden comment is shown as well."]
    shown = 0
    for p in paths:
        rel = p.relative_to(folder).as_posix()
        if kind(p) not in ("instructions", "code: read it"):
            continue
        body = visible(p.read_bytes().decode("utf-8", "replace"))
        if len(body) > 200_000 or shown > 1_500_000:
            out += ["", f"### {rel}", "", f"Too long to show here ({len(body):,} characters). Open it in `{p}`."]
            continue
        shown += len(body)
        out += ["", f"### {rel}", "", fence(body) + "text", body, fence(body)]
    out += ["", "## Approve it", ""]
    if stop:
        out += ["You can't. The check found something that blocks this skill. Drop it, or report the repo to its owner."]
    else:
        out += ["If you've read this and you're happy, open a terminal and run:", "", fence("") + "bash", command(name, to), fence(""), "",
                "It shows the findings again and asks you to type the skill's name. That installs it, keeping a backup of",
                "any older copy. In the Claude desktop app you can use the Terminal panel in the Code tab. On Windows use",
                "PowerShell. If you're not happy, tell Claude to drop it."]
    (staged / "REVIEW.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    write_json(staged / "review.json", {"fingerprint": stamp, "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                        "stop": stop, "look": look})
    print(f"Review written: {staged / 'REVIEW.md'}")
    print(f"{name} from {src.get('url', 'unknown')} (licence: {src.get('licence', 'unknown')})")
    for label, rows in (("STOP", stop), ("LOOK", look)):
        for row in rows:
            print(f"{label}  {row}")
    print(f"Changed from the author's version: {len(summary)} file(s)")
    if stop:
        print("Result: do not install. It can't be approved.")
        return 2
    print("Next: a person reads REVIEW.md, then approves it in their own terminal with:")
    print(f"  {command(name, to)}")
    print("Claude, Codex and scheduled runs can't approve it. Don't run that command for them.")
    return 0


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def cmd_approve(args) -> int:
    name = safe_name(args.name)
    if name in OWN:
        raise SystemExit(f"{name} is part of Skill Scan, so a downloaded skill can't replace it. Not installed.")
    staged = STAGING / name
    folder = staged / "custom"
    if not (folder / "SKILL.md").is_file():
        raise SystemExit(f"{name} is not in staging. Run fetch first.")
    if not interactive():
        raise SystemExit("Not installed. Human review is required: a person has to run this command themselves, in a terminal, "
                         "after reading REVIEW.md. Claude, Codex and scheduled runs can't approve a skill.")
    review = read_json(staged / "review.json", None)
    if not review:
        raise SystemExit(f"{name} hasn't been reviewed. Run review first, then read {staged / 'REVIEW.md'}.")
    stamp = fingerprint(folder)
    if stamp != review.get("fingerprint"):
        raise SystemExit(f"{name} changed after its review. Run review again and read the new {staged / 'REVIEW.md'}.")
    stop, look = check(folder)
    if stop:
        print("\n".join(f"STOP  {row}" for row in stop))
        raise SystemExit("Not installed.")
    src = read_json(staged / "source.json", {})
    print(f"\n{name} from {src.get('url', 'unknown')}\nCommit {src.get('commit', 'unknown')}, licence {src.get('licence', 'unknown')}")
    print("\n".join(f"LOOK  {row}" for row in look) or "Nothing flagged.")
    print(f"Review: {staged / 'REVIEW.md'}\nIt will be installed in {SKILL_DIRS[args.to] / name}\n")
    try:
        typed = input(f"Have you read the review? Type {name} to approve and install it, or press Enter to stop: ").strip()
    except EOFError:
        typed = ""
    if typed != name:
        print("Not approved. Nothing was installed.")
        return 1
    approval = {"name": name, "source": src.get("url"), "commit": src.get("commit"), "fingerprint": stamp, "to": args.to,
                "approved_by": getpass.getuser(), "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    write_json(staged / "approval.json", approval)
    with open(HOME / "approvals.jsonl", "a", encoding="utf-8") as log:
        log.write(json.dumps(approval) + "\n")
    return install(name, args.to, stamp, approval)


def install(name: str, to: str, stamp: str, approval: dict) -> int:
    target = SKILL_DIRS[to] / name
    if target.is_symlink():
        raise SystemExit(f"{target} is a link to another folder. Not touched.")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{name}.skill-scan-tmp"
    if temp.exists():
        shutil.rmtree(temp)
    shutil.copytree(STAGING / name / "custom", temp, symlinks=True)
    if fingerprint(temp) != stamp or check(temp)[0]:  # the copy going in is the copy that was approved
        shutil.rmtree(temp)
        raise SystemExit("The skill changed while it was being installed. Nothing was installed.")
    write_json(temp / ".skill-scan.json", {**read_json(STAGING / name / "source.json", {}), "approval": approval})
    if target.exists():
        backup = HOME / "backups" / f"{name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(target), str(backup))
        print(f"Your old copy is in {backup}")
    temp.rename(target)
    print(f"Installed {target}\nTo remove it, delete that folder.")
    return 0


def cmd_waiting(args) -> int:
    rows = []
    for staged in sorted(p for p in STAGING.glob("*") if p.is_dir() and (p / "custom" / "SKILL.md").is_file()):
        stamp = fingerprint(staged / "custom")
        review, approval = read_json(staged / "review.json", {}), read_json(staged / "approval.json", {})
        if approval.get("fingerprint") == stamp:
            continue  # installed as reviewed
        if not review:
            state = "not reviewed yet: run review"
        elif review.get("fingerprint") != stamp:
            state = "changed since its review: run review again"
        elif review.get("stop"):
            state = "blocked by the check: drop it"
        else:
            state = f"waiting for a person to approve it ({len(review.get('look', []))} thing(s) to look at). Review: {staged / 'REVIEW.md'}"
        rows.append(f"{staged.name}: {state}")
    print("\n".join(rows) or "Nothing is waiting.")
    return 0


def cmd_drop(args) -> int:
    target = STAGING / safe_name(args.name)
    if not target.is_dir() or target.is_symlink():
        raise SystemExit(f"{args.name} is not in staging.")
    shutil.rmtree(target)
    print(f"Removed {args.name} from staging. Nothing you have installed was touched.")
    return 0


def cmd_done(args) -> int:
    data = read_json(LATEST, {})
    seen = set(read_json(SEEN, []))
    seen |= {f"{r['repo']}#{s['name']}" for r in data.get("with_skills", []) for s in r["skills"]}
    write_json(SEEN, sorted(seen))
    print(f"{len(seen)} skills marked as seen")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("scan")
    p.add_argument("--since", choices=("daily", "weekly", "monthly"), default="weekly")
    p.add_argument("--repos", type=int, default=0, help="how many AI repos to open (default 45, or 100 with GITHUB_TOKEN)")
    p.add_argument("--per-repo", type=int, default=25, help="most skills to list from one repo")
    p.set_defaults(run=cmd_scan)
    p = sub.add_parser("new")
    p.add_argument("--all", action="store_true", help="include skills from earlier scans that you passed on")
    p.add_argument("--page", type=int, default=1)
    p.set_defaults(run=cmd_new)
    sub.add_parser("installed").set_defaults(run=cmd_installed)
    p = sub.add_parser("fetch")
    p.add_argument("repo")
    p.add_argument("skill", help="the skill's name from the list, or its folder in the repo")
    p.set_defaults(run=cmd_fetch)
    p = sub.add_parser("check")
    p.add_argument("name")
    p.set_defaults(run=cmd_check)
    p = sub.add_parser("review", help="write REVIEW.md for a person to read")
    p.add_argument("name")
    p.add_argument("--to", choices=tuple(SKILL_DIRS), default=None, help="which tool the approve command should install for")
    p.set_defaults(run=cmd_review)
    for word in ("approve", "install"):  # install is kept as another name, so older instructions still meet the human step
        p = sub.add_parser(word, help="a person, in their own terminal: approve a reviewed skill and install it")
        p.add_argument("name")
        p.add_argument("--to", choices=tuple(SKILL_DIRS), default=None)
        p.set_defaults(run=cmd_approve)
    sub.add_parser("waiting", help="list the skills in staging and where each one is").set_defaults(run=cmd_waiting)
    p = sub.add_parser("drop")
    p.add_argument("name")
    p.set_defaults(run=cmd_drop)
    sub.add_parser("done").set_defaults(run=cmd_done)
    args = ap.parse_args()
    if getattr(args, "to", "unset") is None:
        args.to = default_tool()
    try:
        return args.run(args)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
