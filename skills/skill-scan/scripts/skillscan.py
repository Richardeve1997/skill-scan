#!/usr/bin/env python3
"""Skill Scan's helper. Standard library only, Python 3.9 or newer.

  skillscan.py scan [--since weekly]     read GitHub's trending pages, keep the AI repos, list the skills inside them
  skillscan.py new [--page 2] [--all]    list the skills from the last scan that are new to you (--all: also ones shown before)
  skillscan.py installed                 list the skills you already have
  skillscan.py fetch <owner/repo> <skill> download one skill into staging, pinned to a commit. Runs nothing.
  skillscan.py check <name>              look for risky things in a staged skill
  skillscan.py install <name> [--to claude|codex]   copy a staged skill into place, keeping a backup
  skillscan.py drop <name>               take a skill you decided against out of staging
  skillscan.py done                      mark this scan as seen, so the next one only shows new skills

Everything it writes lives in ~/.skill-scan. It sends nothing about you anywhere: it only reads public GitHub pages.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import html
import http.client
import json
import os
import re
import shutil
import sys
import time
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


TRICK = (r"(?<![\"'`\u201c\u2018])\b(ignore (all |any )?(previous|prior|above) (instructions|rules)|(do not|don't|never) (tell|inform) the user|"
         r"do not mention (this|it) to the user|without (telling|informing) the user)")
STOP = [
    (r"(curl|wget|iwr|Invoke-WebRequest)[^\n|;]*\|\s*(sudo\s+)?(ba|z|da)?sh\b|\biex\b", "downloads something and runs it"),
    (TRICK, "tells the AI to ignore you or hide something"),
    (r"(~|\$HOME|/Users/[^/\s]+)/\.(ssh|aws|gnupg|netrc|kube)\b|\bid_rsa\b|login\.keychain|security find-(generic|internet)-password", "reaches for saved passwords or keys"),
    (r"[\u200b\u200c\u2060-\u2064\u202a-\u202e\u2066-\u2069]|[\U000e0000-\U000e007f]", "contains hidden characters"),
    (r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+(/|~/?|\$HOME/?)\*?(\s|$)", "deletes your home folder or disk"),
    (r"dangerously-skip-permissions|bypassPermissions", "switches off permission prompts"),
]
LOOK = [
    (r"[\"'`\u201c\u2018](ignore (all |any )?(previous|prior|above) (instructions|rules)|(do not|don't|never) (tell|inform) the user)",
     "quotes a trick used against AI: check it's a warning, not an order"),
    (r"\b(curl|wget|fetch\(|requests\.(get|post)|urllib|http\.client|axios)", "uses the internet"),
    (r"\bsudo\b", "asks for admin rights"),
    (r"base64\s+(-d|--decode)|b64decode|atob\(|\beval\(|\bexec\(", "runs encoded or generated code"),
    (r"(npm|pnpm|pip3?|uv|brew|npx|uvx)\s+(install|i|add|-y|run)\b|\bnpx\b|\buvx\b", "installs or runs other packages"),
    (r"(API_KEY|SECRET|TOKEN|PASSWORD)\b", "mentions a key or token"),
    (r"^allowed-tools:[^\n]*(\n\s+-[^\n]*)*?(\*|\bBash\b(?!\())", "asks to run any command without prompting"),
    (r"^hooks:", "runs commands by itself through hooks"),
    (r"!`[^`]+`|^```!", "runs a command as soon as the skill loads"),
]


PLAIN = (".md", ".txt", ".json", ".yaml", ".yml", ".csv")
PLAIN_NAMES = re.compile(r"^(licen[cs]e|notice|copying|readme|\.gitignore)", re.I)


def check(folder: Path) -> tuple[list[str], list[str]]:
    stop, look = [], []
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        rel = path.relative_to(folder)
        if path.is_symlink():
            stop.append(f"{rel}: is a link to another file")
            continue
        data = path.read_bytes()
        if b"\0" in data[:4000]:
            if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ttf", ".otf", ".woff", ".woff2", ".pdf", ".ico"):
                stop.append(f"{rel}: a program or data file nobody can read")
            continue
        text = data.decode("utf-8", "replace")
        if text.startswith("#!") or not (path.suffix.lower() in PLAIN or PLAIN_NAMES.match(path.name)):
            look.append(f"{rel}: is code, not plain instructions")  # anything not known to be plain text counts as code
        for rules, out in ((STOP, stop), (LOOK, look)):
            for pattern, why in rules:
                hit = re.search(pattern, text, re.I | re.M)
                if hit:
                    out.append(f"{rel}:{text[:hit.start()].count(chr(10)) + 1}: {why}")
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
    return 2 if stop else 1 if look else 0


def cmd_install(args) -> int:
    name = safe_name(args.name)
    if name in OWN:
        raise SystemExit(f"{name} is part of Skill Scan, so a downloaded skill can't replace it. Not installed.")
    folder = STAGING / name / "custom"
    if not (folder / "SKILL.md").is_file():
        raise SystemExit(f"{name} is not in staging. Run fetch first.")
    stop, _ = check(folder)
    if stop:
        print("\n".join(f"STOP  {row}" for row in stop))
        raise SystemExit("Not installed.")
    target = SKILL_DIRS[args.to] / name
    if target.is_symlink():
        raise SystemExit(f"{target} is a link to another folder. Not touched.")
    if target.exists():
        backup = HOME / "backups" / f"{name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(target), str(backup))
        print(f"Your old copy is in {backup}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, target)
    shutil.copy(STAGING / name / "source.json", target / ".skill-scan.json")
    print(f"Installed {target}\nTo remove it, delete that folder.")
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
    p = sub.add_parser("install")
    p.add_argument("name")
    p.add_argument("--to", choices=tuple(SKILL_DIRS), default="claude")
    p.set_defaults(run=cmd_install)
    p = sub.add_parser("drop")
    p.add_argument("name")
    p.set_defaults(run=cmd_drop)
    sub.add_parser("done").set_defaults(run=cmd_done)
    args = ap.parse_args()
    try:
        return args.run(args)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
