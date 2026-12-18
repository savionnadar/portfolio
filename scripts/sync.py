import base64
import json
import os
import re
from pathlib import Path
import requests

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GH_TARGET_USER = "savionnadar"
JSON_PATH = Path(os.environ.get("JSON_PATH", "data/projects.json"))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

GH_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
if GITHUB_TOKEN:
    GH_HEADERS["Authorization"] = f"Bearer {GITHUB_TOKEN}"


def normalize_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def slugify_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return slug or "project"


def extract_year(repo: dict) -> str:
    timestamp = (
        repo.get("updated_at")
        or repo.get("pushed_at")
        or repo.get("created_at")
        or ""
    )
    return timestamp[:4] if len(timestamp) >= 4 else "2026"


def is_owned_by_target_user(repo: dict) -> bool:
    owner_login = ((repo.get("owner") or {}).get("login") or "").strip().lower()
    if owner_login:
        return owner_login == GH_TARGET_USER.lower()
    full_name = (repo.get("full_name") or "").strip().lower()
    return full_name.startswith(f"{GH_TARGET_USER.lower()}/")


def load_projects() -> list[dict]:
    if not JSON_PATH.exists():
        return []
    raw = JSON_PATH.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError(f"{JSON_PATH} must contain a top-level JSON array.")
    return data


def fetch_starred_repos() -> list[dict]:
    repos: list[dict] = []
    page = 1
    per_page = 100
    base_url = f"https://api.github.com/users/{GH_TARGET_USER}/starred"
    print(f"Querying starred endpoint: {base_url}")

    while True:
        url = f"{base_url}?per_page={per_page}&page={page}"
        resp = requests.get(url, headers=GH_HEADERS, timeout=20)
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        repos.extend(batch)
        if len(batch) < per_page:
            break
        page += 1

    owned_repos = [r for r in repos if is_owned_by_target_user(r)]
    skipped_count = len(repos) - len(owned_repos)
    print(
        f"Total starred repos returned: {len(repos)} | "
        f"Owned by {GH_TARGET_USER}: {len(owned_repos)} | "
        f"Skipped (not owned by {GH_TARGET_USER}): {skipped_count}"
    )
    for r in owned_repos:
        print(
            f"  [OWNED STARRED] id={r.get('id')} "
            f"full_name={r.get('full_name')} url={r.get('html_url')}"
        )
    return owned_repos


def fetch_readme(full_name: str) -> str:
    url = f"https://api.github.com/repos/{full_name}/readme"
    resp = requests.get(url, headers=GH_HEADERS, timeout=15)
    if resp.status_code != 200:
        return ""
    encoded = resp.json().get("content", "")
    if not encoded:
        return ""
    try:
        decoded = base64.b64decode(encoded).decode("utf-8", errors="ignore")
        return decoded[:6000]
    except Exception:
        return ""


def clean_single_line(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).rstrip(".").strip()


def compress_info_from_description(
    description: str, repo_name: str, language: str
) -> str:
    desc_clean = clean_single_line(description)
    if desc_clean:
        # Take the first complete sentence/clause without ever slicing mid-sentence.
        first_sentence = re.split(r"(?<=[.!?])\s+|\s+-\s+|\s+—\s+", desc_clean)[0].strip()
        first_sentence = first_sentence.rstrip(".!?,;:")
        if first_sentence:
            return first_sentence
    clean_title = re.sub(r"[-_]+", " ", repo_name).strip()
    lang_label = language.strip() if language else "software"
    return f"{clean_title} is a {lang_label} project built for everyday use"


def call_gemini_json(prompt: str) -> dict | None:
    if not GEMINI_API_KEY:
        return None
    api_url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    resp = requests.post(api_url, json=payload, timeout=35)
    resp.raise_for_status()
    raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw_text)
    return parsed if isinstance(parsed, dict) else None


def build_new_entry(repo: dict, readme: str, project_id: str) -> dict:
    repo_name = repo.get("name") or "Project"
    full_name = repo.get("full_name") or repo_name
    repo_url = repo.get("html_url") or ""
    repo_desc = clean_single_line(repo.get("description") or "")
    language = repo.get("language") or ""
    year = extract_year(repo)
    placeholder_image = f"visuals/{project_id}.png"

    fallback_description = (
        repo_desc
        if repo_desc
        else f"A project repository ({full_name}) curated from starred GitHub work."
    )
    fallback_info = compress_info_from_description(
        fallback_description, repo_name, language
    )

    fallback = {
        "id": project_id,
        "title": repo_name,
        "info": fallback_info,
        "description": fallback_description,
        "details": [
            f"{repo_name} is a project tracked from {full_name} ({language or 'general'}). "
            + (
                repo_desc
                if repo_desc
                else "Built to explore practical software and interactive ideas."
            ),
            "Structured around clear, focused functionality with straightforward setup and hands-on experimentation.",
            f"Last updated in {year}; kept in sync automatically from GitHub stars.",
        ],
        "link": repo_url,
        "image": placeholder_image,
        "alt": f"{repo_name} project interface preview",
        "year": year,
        "visible": True,
    }

    if not GEMINI_API_KEY:
        print("Warning: GEMINI_API_KEY is not set; using fallback metadata for new repo.")
        return fallback

    prompt = (
        "You are creating a new portfolio `projects.json` entry for a GitHub repository.\n"
        "Write in a grounded, human, thoughtful builder voice: clear, specific, empathetic to users, "
        "and free of marketing clichés or hype.\n\n"
        "Follow these rules strictly:\n"
        "1. `title`: Clean display title for the project.\n"
        "2. `description`: A short paragraph (1-2 sentences) explaining what the project is "
        "and how it is used.\n"
        "3. `info`: A COMPLETE, grammatically sound ~10-word statement describing what the project is "
        "for the website card. It must be shorter than `description`, never identical to `description`, "
        "never truncated mid-sentence, and have no trailing period.\n"
        "4. `details`: An array of EXACTLY 3 concise, substantive paragraphs covering: "
        "(a) what it is and why it matters, (b) key technical/design details, and (c) takeaways or how it's used.\n"
        f"5. `image`: Always set to `{placeholder_image}`.\n"
        "6. `alt`: Short, natural alt text describing the visual preview for this project "
        "(e.g., 'Scribe notes and to-do app interface', never 'Placeholder image...').\n"
        f"7. `year`: Always set to `{year}`.\n"
        "8. `visible`: Always set to `true`.\n\n"
        f"Repository full_name: {full_name}\n"
        f"Repository description: {repo_desc or 'None'}\n"
        f"Primary language: {language or 'Unknown'}\n"
        f"Last updated year: {year}\n"
        f"README.md:\n{readme or 'No README.md available.'}\n\n"
        "Return ONLY valid JSON matching this exact schema:\n"
        "{\n"
        '  "title": "string",\n'
        '  "info": "string",\n'
        '  "description": "string",\n'
        '  "details": ["string", "string", "string"],\n'
        '  "image": "string",\n'
        '  "alt": "string",\n'
        '  "year": "string",\n'
        '  "visible": true\n'
        "}"
    )

    try:
        parsed = call_gemini_json(prompt)
        if not parsed:
            return fallback

        details = parsed.get("details")
        if not isinstance(details, list) or len(details) != 3:
            details = fallback["details"]
        else:
            details = [str(d).strip() for d in details]

        description_val = clean_single_line(
            str(parsed.get("description") or fallback["description"])
        )
        info_val = clean_single_line(str(parsed.get("info") or ""))

        # Re-ask Gemini once if `info` is empty, identical to `description`, or longer than it.
        if (
            not info_val
            or info_val.lower() == description_val.lower()
            or len(info_val) >= len(description_val)
        ):
            shorten_prompt = (
                "Rewrite this project description as ONE complete, natural statement of "
                "approximately 10 words stating what the project is. "
                "It must be a full grammatical thought (no cut-off sentences) and have no trailing period. "
                'Return ONLY JSON: {"info": "string"}\n\n'
                f"Description: {description_val}"
            )
            shortened = call_gemini_json(shorten_prompt)
            candidate = clean_single_line(str((shortened or {}).get("info") or ""))
            if candidate and len(candidate) < len(description_val):
                info_val = candidate
            else:
                info_val = compress_info_from_description(
                    description_val, repo_name, language
                )

        return {
            "id": project_id,
            "title": str(parsed.get("title") or fallback["title"]).strip(),
            "info": info_val,
            "description": description_val,
            "details": details,
            "link": repo_url,
            "image": placeholder_image,
            "alt": str(parsed.get("alt") or fallback["alt"]).strip(),
            "year": year,
            "visible": True,
        }
    except Exception as exc:
        print(f"Warning: AI enrichment failed for {full_name}: {exc}")
        return fallback


def find_matching_repo(
    item: dict, owned_starred_repos: list[dict], already_matched: set[str]
) -> dict | None:
    item_link = normalize_url(item.get("link") or "")
    item_id = slugify_id(item.get("id") or "")
    item_title = slugify_id(item.get("title") or "")

    for repo in owned_starred_repos:
        s_full = (repo.get("full_name") or "").strip().lower()
        if s_full in already_matched:
            continue

        s_url = normalize_url(repo.get("html_url") or "")
        s_homepage = normalize_url(repo.get("homepage") or "")
        s_name = slugify_id(repo.get("name") or "")

        if item_link and item_link in {s_url, s_homepage}:
            return repo
        if item_id and (
            item_id == s_name
            or s_name.startswith(f"{item_id}-")
            or item_id.startswith(f"{s_name}-")
        ):
            return repo
        if item_title and item_title == s_name:
            return repo
        if s_name and f"://{s_name}." in item_link:
            return repo

    return None


def main() -> None:
    projects = load_projects()
    owned_starred_repos = fetch_starred_repos()

    if not owned_starred_repos and projects:
        print(
            f"Warning: 0 starred repos owned by {GH_TARGET_USER} returned; "
            "leaving existing projects untouched to avoid accidental wipe."
        )
        return

    starred_lookup: dict[str, dict] = {}
    for repo in owned_starred_repos:
        full_name = (repo.get("full_name") or "").strip().lower()
        if full_name:
            starred_lookup[full_name] = repo

    updated_projects: list[dict] = []
    matched_full_names: set[str] = set()
    visible_count = 0
    hidden_count = 0
    added_count = 0

    for item in projects:
        if not isinstance(item, dict):
            continue

        preserved = dict(item)
        repo_match = find_matching_repo(item, owned_starred_repos, matched_full_names)

        if repo_match:
            s_full = (repo_match.get("full_name") or "").strip().lower()
            matched_full_names.add(s_full)
            preserved["visible"] = True
            visible_count += 1
            print(
                f"Preserved existing project (visible: true): "
                f"id={preserved.get('id')} <- {repo_match.get('full_name')}"
            )
        else:
            preserved["visible"] = False
            hidden_count += 1
            print(
                f"Preserved existing project (visible: false): "
                f"id={preserved.get('id')}"
            )

        updated_projects.append(preserved)

    existing_ids = {p.get("id") for p in updated_projects}

    for s_full, repo in starred_lookup.items():
        if s_full in matched_full_names:
            continue

        repo_name = repo.get("name") or "Project"
        base_id = slugify_id(repo_name)
        project_id = base_id
        counter = 2
        while project_id in existing_ids:
            project_id = f"{base_id}-{counter}"
            counter += 1
        existing_ids.add(project_id)

        full_name = repo.get("full_name", "")
        print(
            f"Adding new starred repo owned by {GH_TARGET_USER}: "
            f"{full_name} -> id={project_id} (visible: true)"
        )
        readme = fetch_readme(full_name) if full_name else ""
        new_entry = build_new_entry(repo, readme, project_id=project_id)
        updated_projects.append(new_entry)
        added_count += 1

    JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    JSON_PATH.write_text(
        json.dumps(updated_projects, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"Summary: {visible_count} preserved visible, {hidden_count} preserved hidden, "
        f"{added_count} added -> {JSON_PATH}."
    )


if __name__ == "__main__":
    main()
