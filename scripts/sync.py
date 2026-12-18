#!/usr/bin/env python3
"""Sync GitHub starred repos owned by savionnadar into a JSON portfolio file.

- Existing entries are never rewritten; only their `visible` flag is toggled.
- Only starred repos owned by GH_TARGET_USER can match or be added.
- If the API returns 0 owned repos while the JSON already has entries, abort
  without writing so existing data is never wiped by a bad fetch.

Env:
  GITHUB_TOKEN    optional, bearer token for higher rate limits
  JSON_PATH       defaults to data/projects.json
  GEMINI_API_KEY  optional, falls back to deterministic metadata
"""

import base64
import json
import os
import re
import sys
from pathlib import Path

import requests

GH_TARGET_USER = "savionnadar"
JSON_PATH = Path(os.environ.get("JSON_PATH", "data/projects.json"))
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_STARS_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

GITHUB_API = "https://api.github.com"
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent?key={key}"
)
README_LIMIT = 6000
DEFAULT_YEAR = "2026"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")


def norm_url(value: str) -> str:
    return (value or "").strip().rstrip("/").lower()


def github_headers() -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "portfolio-stars-sync",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def is_owned_by_target_user(repo: dict) -> bool:
    owner = repo.get("owner") or {}
    login = (owner.get("login") or "").lower()
    if login:
        return login == GH_TARGET_USER.lower()
    full_name = (repo.get("full_name") or "").lower()
    return full_name.startswith(f"{GH_TARGET_USER.lower()}/")


def collapse_info(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text.rstrip(".").strip()


def pick_year(repo: dict) -> str:
    for key in ("updated_at", "pushed_at", "created_at"):
        m = re.match(r"(\d{4})", repo.get(key) or "")
        if m:
            return m.group(1)
    return DEFAULT_YEAR


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #

def fetch_starred_repos() -> list[dict]:
    """Return every starred repo for the target user (all pages)."""
    repos: list[dict] = []
    page = 1
    while True:
        url = f"{GITHUB_API}/users/{GH_TARGET_USER}/starred"
        resp = requests.get(
            url,
            headers=github_headers(),
            params={"per_page": 100, "page": page},
            timeout=30,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not isinstance(batch, list) or not batch:
            break
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return repos


def fetch_readme(full_name: str) -> str:
    try:
        resp = requests.get(
            f"{GITHUB_API}/repos/{full_name}/readme",
            headers=github_headers(),
            timeout=30,
        )
        if resp.status_code != 200:
            return ""
        data = resp.json()
        content = data.get("content") or ""
        if data.get("encoding") == "base64":
            decoded = base64.b64decode(content).decode("utf-8", errors="replace")
        else:
            decoded = content
        return decoded[:README_LIMIT]
    except Exception as exc:  # noqa: BLE001
        print(f"Warning: could not fetch README for {full_name}: {exc}")
        return ""


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #

def _rule_link(item: dict, repo: dict) -> bool:
    link = norm_url(item.get("link", ""))
    if not link:
        return False
    candidates = {norm_url(repo.get("html_url", "")), norm_url(repo.get("homepage") or "")}
    candidates.discard("")
    return link in candidates


def _rule_id(item: dict, repo: dict) -> bool:
    item_id = slugify(item.get("id", ""))
    name = slugify(repo.get("name", ""))
    if not item_id or not name:
        return False
    return item_id == name or item_id.startswith(name + "-") or name.startswith(item_id + "-")


def _rule_title(item: dict, repo: dict) -> bool:
    title = slugify(item.get("title", ""))
    name = slugify(repo.get("name", ""))
    return bool(title) and title == name


def _rule_link_host(item: dict, repo: dict) -> bool:
    link = (item.get("link") or "").lower()
    name = slugify(repo.get("name", ""))
    return bool(link) and bool(name) and f"://{name}." in link


MATCH_RULES = (_rule_link, _rule_id, _rule_title, _rule_link_host)


def find_match(item: dict, owned: list[dict], already_matched: set[str]) -> dict | None:
    for rule in MATCH_RULES:
        for repo in owned:
            full = (repo.get("full_name") or "").lower()
            if full in already_matched:
                continue
            if rule(item, repo):
                return repo
    return None


# --------------------------------------------------------------------------- #
# New project generation
# --------------------------------------------------------------------------- #

def unique_id(base: str, taken: set[str]) -> str:
    base = base or "project"
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def pretty_title(name: str) -> str:
    words = [w for w in re.split(r"[-_\s]+", name or "") if w]
    if not words:
        return "Untitled"
    return " ".join(w if any(c.isupper() for c in w) else w.capitalize() for w in words)


def fallback_metadata(repo: dict) -> dict:
    name = repo.get("name") or "project"
    title = pretty_title(name)
    description = (repo.get("description") or "").strip()
    language = (repo.get("language") or "").strip()

    topics = ", ".join((repo.get("topics") or [])[:4])
    if description:
        # info is the bare one-liner; description expands on it so the two differ.
        info = collapse_info(description)
        first = info + "."
        extra = f" It is written in {language}" if language else " It is hosted on GitHub"
        extra += f" and covers {topics}." if topics else ", with the full source and history in the repository."
        desc = first + extra
    elif language:
        info = f"{title}, a {language} project"
        desc = f"{title} is a {language} project hosted on GitHub, with its source and history in the repository."
    else:
        info = f"{title}, a project hosted on GitHub"
        desc = f"{title} is a project hosted on GitHub, with its source and history in the repository."

    lang_phrase = f" written in {language}" if language else ""
    details = [
        f"{title} is a repository{lang_phrase} that I keep on GitHub. "
        + (description if description else "The repository has no written description yet."),
        "The code lives in the repository itself, so the source and commit history "
        "are the best reference for how it is structured and how it has changed.",
        "See the repository for setup steps and usage. Notes and write-ups can be "
        "added here later as the project evolves.",
    ]
    return {
        "title": title,
        "info": info,
        "description": desc,
        "details": details,
        "alt": f"Preview of {title}",
    }


def gemini_metadata(repo: dict, readme: str) -> dict | None:
    """Return validated metadata from Gemini, or None to trigger the fallback."""
    if not GEMINI_API_KEY:
        print("Warning: GEMINI_API_KEY not set; using fallback metadata.")
        return None

    prompt = (
        "You write portfolio copy for a developer's own GitHub project. Use a grounded, "
        "human builder voice: specific, plain, no marketing hype, and never a generic "
        "'A Python project built by...' template. Base everything on the facts below.\n\n"
        f"Repository: {repo.get('full_name')}\n"
        f"Description: {repo.get('description') or '(none)'}\n"
        f"Language: {repo.get('language') or '(unknown)'}\n"
        f"Topics: {', '.join(repo.get('topics') or []) or '(none)'}\n"
        f"README (truncated):\n{readme or '(no README)'}\n\n"
        "Return a JSON object with exactly these keys:\n"
        '- "title": clean display title\n'
        '- "info": card one-liner of about 10 words, specific to what the project does, '
        "single line, no trailing period\n"
        '- "description": 1-2 sentences (about 25-40 words) expanding on the project with '
        "extra detail beyond info; it must be clearly longer than info and not repeat it\n"
        '- "details": array of exactly 3 concise, substantive paragraphs '
        "(purpose/context, technical/design details, usage/takeaways)\n"
        '- "alt": short, natural alt text for a preview image of the project'
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        resp = requests.post(GEMINI_URL.format(key=GEMINI_API_KEY), json=body, timeout=60)
        resp.raise_for_status()
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("response is not a JSON object")

        details = data.get("details")
        if (
            not isinstance(details, list)
            or len(details) != 3
            or not all(isinstance(d, str) and d.strip() for d in details)
        ):
            raise ValueError("details must be a list of exactly 3 strings")

        fb = fallback_metadata(repo)

        def text_or(key: str) -> str:
            val = data.get(key)
            return val.strip() if isinstance(val, str) and val.strip() else fb[key]

        info = collapse_info(data.get("info") if isinstance(data.get("info"), str) else "")
        description = text_or("description")
        # info must be clearly shorter than description; otherwise use the fallback pair.
        if not info or len(info) >= len(description) * 0.8:
            print(f"Warning: Gemini info not shorter than description for {repo.get('full_name')}; using fallback info/description.")
            info, description = fb["info"], fb["description"]
        return {
            "title": text_or("title"),
            "info": info,
            "description": description,
            "details": [d.strip() for d in details],
            "alt": text_or("alt"),
        }
    except Exception as exc:  # noqa: BLE001
        print(f"Warning: Gemini enrichment failed for {repo.get('full_name')}: {exc}")
        return None


def build_new_project(repo: dict, project_id: str, readme: str) -> dict:
    meta = gemini_metadata(repo, readme) or fallback_metadata(repo)
    return {
        "id": project_id,
        "title": meta["title"],
        "info": meta["info"],
        "description": meta["description"],
        "details": meta["details"],
        "link": repo.get("html_url") or f"https://github.com/{repo.get('full_name')}",
        "image": f"visuals/{project_id}.png",
        "alt": meta["alt"],
        "year": pick_year(repo),
        "visible": True,
    }


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def load_existing() -> list:
    if not JSON_PATH.exists():
        return []
    data = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{JSON_PATH} must contain a top-level JSON array")
    return data


def main() -> int:
    try:
        existing = load_existing()
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"Error: cannot read {JSON_PATH}: {exc}")
        return 1

    try:
        starred = fetch_starred_repos()
    except requests.RequestException as exc:
        print(f"Error: failed to fetch starred repos: {exc}")
        return 1

    owned: list[dict] = []
    for repo in starred:
        if is_owned_by_target_user(repo):
            owned.append(repo)
            print(f"[OWNED STARRED] {repo.get('full_name')}")
        else:
            print(f"[SKIPPED] not owned by {GH_TARGET_USER}: {repo.get('full_name')}")
    print(f"Starred: {len(starred)} total, {len(owned)} owned by {GH_TARGET_USER}")

    if not owned and existing:
        print(
            "Abort: 0 owned starred repos returned but the JSON already has "
            f"{len(existing)} entries. Not writing, to avoid wiping data."
        )
        return 1

    # Preserve existing entries; only toggle visibility.
    already_matched: set[str] = set()
    visible_count = 0
    hidden_count = 0
    for item in existing:
        if not isinstance(item, dict):
            continue
        repo = find_match(item, owned, already_matched)
        if repo:
            already_matched.add((repo.get("full_name") or "").lower())
            item["visible"] = True
            visible_count += 1
        else:
            item["visible"] = False
            hidden_count += 1

    # Add owned starred repos that matched nothing.
    taken_ids = {
        str(item.get("id")) for item in existing if isinstance(item, dict) and item.get("id")
    }
    added = 0
    for repo in owned:
        full = (repo.get("full_name") or "").lower()
        if full in already_matched:
            continue
        project_id = unique_id(slugify(repo.get("name", "")), taken_ids)
        taken_ids.add(project_id)
        readme = fetch_readme(repo.get("full_name", ""))
        existing.append(build_new_project(repo, project_id, readme))
        already_matched.add(full)
        added += 1
        visible_count += 1
        print(f"[ADDED] {repo.get('full_name')} -> {project_id}")

    JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    JSON_PATH.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Done: {visible_count} visible, {hidden_count} hidden, {added} added -> {JSON_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
