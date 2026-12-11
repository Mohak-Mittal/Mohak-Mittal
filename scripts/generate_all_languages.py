#!/usr/bin/env python3
"""Generate an SVG chart of all languages across public and private owned repositories."""
import base64
import html
import json
import os
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME", "Mohak-Mittal")
TOKEN = os.environ.get("LANGUAGE_SCAN_TOKEN", "").strip()
OUTPUT = Path("all_languages.svg")
API = "https://api.github.com"
PER_PAGE = 100

# Set to True to show "X private repositories included" in the chart subtitle.
SHOW_PRIVATE_COUNT = False
# Set to True to skip forked repositories.
EXCLUDE_FORKS = False

def api_get(path):
    """GET a GitHub API path with retries for rate limits and transient errors."""
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "all-repository-languages-generator",
    })
    last_error = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            remaining = exc.headers.get("X-RateLimit-Remaining")
            rate_limited = exc.code == 429 or (exc.code == 403 and remaining == "0")
            if (rate_limited or exc.code >= 500) and attempt < 3:
                reset = exc.headers.get("X-RateLimit-Reset")
                if rate_limited and reset and reset.isdigit():
                    wait = max(2, min(120, int(reset) - int(time.time())))
                else:
                    wait = 5 * (attempt + 1)
                print(f"HTTP {exc.code}; retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                last_error = exc
                continue
            raise RuntimeError(
                f"GitHub API HTTP {exc.code} for {path}. "
                f"Check token permissions/access. Response: {body[:500]}"
            ) from exc
        except urllib.error.URLError as exc:
            last_error = exc
            if attempt < 3:
                wait = 5 * (attempt + 1)
                print(f"Network error ({exc.reason}); retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            raise RuntimeError(f"Network error for {path}: {exc.reason}") from exc
    raise RuntimeError(f"API request failed after retries: {path} ({last_error})")


def get_owned_repositories():
    repos, page = [], 1
    while True:
        query = urllib.parse.urlencode({
            "visibility": "all",
            "affiliation": "owner",
            "per_page": PER_PAGE,
            "page": page,
            "sort": "full_name",
        })
        batch = api_get("/user/repos?" + query)
        if not isinstance(batch, list):
            raise RuntimeError("Unexpected response while listing repositories.")
        repos.extend(batch)
        print(f"Repository listing page {page}: {len(batch)} repositories")
        if len(batch) < PER_PAGE:
            return repos
        page += 1


# Unreal Engine C++ fallback: GitHub's language API can miss C++ in Unreal projects
# (Blueprint-heavy repos, huge repos, odd layouts), so count it from the git tree.
CPP_EXTENSIONS = (".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".inl")
SKIP_DIRS = {"intermediate", "binaries", "saved", "deriveddatacache", "thirdparty"}


def unreal_cpp_bytes(owner, name, branch):
    """Bytes of hand-written C++ under Source/ folders of an Unreal project (0 if not Unreal)."""
    base = f"/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/git/trees/"
    tree = api_get(base + urllib.parse.quote(branch, safe="") + "?recursive=1")
    entries = tree.get("tree", [])
    if tree.get("truncated"):  # very large repo: read root files plus Source/ and Plugins/ only
        root = api_get(base + urllib.parse.quote(branch, safe=""))
        entries = [e for e in root.get("tree", []) if e["type"] == "blob"]
        for e in root.get("tree", []):
            if e["type"] == "tree" and e["path"] in ("Source", "Plugins"):
                sub = api_get(base + e["sha"] + "?recursive=1")
                entries += [dict(x, path=e["path"] + "/" + x["path"]) for x in sub.get("tree", [])]
    if not any(e["type"] == "blob" and e["path"].endswith(".uproject") for e in entries):
        return 0
    total = 0
    for e in entries:
        if e["type"] != "blob" or not e["path"].lower().endswith(CPP_EXTENSIONS):
            continue
        dirs = e["path"].split("/")[:-1]
        if "Source" in dirs and not any(d.lower() in SKIP_DIRS for d in dirs):
            total += int(e.get("size", 0))
    return total


# ---------------------------------------------------------------------------
# Full repository scan: detects every kind of text file (not just what GitHub's
# language API reports) and counts lines of code. Needs token permission "Contents: read".
#   1. normal repos: stream the tarball (reads every file)
#   2. huge repos (Unreal etc.): read the file list, download only the code files
#   3. anything else: fall back to GitHub's language API (no line count)
# ---------------------------------------------------------------------------
MAX_REPO_KB = 300_000       # repos bigger than this skip the tarball and use the file-list scan
MAX_FILE_BYTES = 25_000_000  # files bigger than this are ignored
LARGE_FILE_NOTE = 3_000_000  # big text files above this size are listed in the log
MAX_BLOB_FETCH = 5000       # most code files downloaded one by one in the file-list scan
# True: total lines of every text file (blank lines, JSON, HTML, config...). False: non-blank code lines only.
COUNT_ALL_LINES = True
MAX_LANGUAGES = 20          # extra small languages are folded into "Other"

CODE_EXT = {
    ".py": "Python", ".pyw": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".html": "HTML", ".htm": "HTML",
    ".css": "CSS", ".scss": "SCSS", ".sass": "SCSS", ".less": "Less", ".vue": "Vue", ".svelte": "Svelte",
    ".astro": "Astro", ".ejs": "EJS", ".pug": "Pug", ".hbs": "Handlebars",
    ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++", ".hh": "C++", ".hxx": "C++", ".inl": "C++",
    ".c": "C", ".cs": "C#", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".swift": "Swift",
    ".go": "Go", ".rs": "Rust", ".php": "PHP", ".rb": "Ruby", ".lua": "Lua", ".dart": "Dart",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".bat": "Batchfile", ".cmd": "Batchfile",
    ".ps1": "PowerShell", ".gd": "GDScript", ".gdshader": "GDShader", ".glsl": "GLSL", ".vert": "GLSL",
    ".frag": "GLSL", ".wgsl": "WGSL", ".hlsl": "HLSL", ".usf": "HLSL", ".ush": "HLSL", ".shader": "ShaderLab",
    ".compute": "HLSL", ".sql": "SQL", ".gradle": "Gradle", ".cmake": "CMake", ".asm": "Assembly",
    ".r": "R", ".pl": "Perl", ".scala": "Scala", ".ex": "Elixir", ".exs": "Elixir", ".ino": "Arduino",
}
CODE_NAMES = {"dockerfile": "Dockerfile", "makefile": "Makefile", "cmakelists.txt": "CMake"}
DATA_EXT = {
    ".json": "JSON", ".uproject": "JSON", ".uplugin": "JSON", ".yml": "YAML", ".yaml": "YAML",
    ".toml": "TOML", ".xml": "XML", ".ini": "INI", ".cfg": "INI",
    ".tscn": "Godot Scene", ".tres": "Godot Scene", ".unity": "Unity Asset", ".prefab": "Unity Asset",
}
SCAN_SKIP_DIRS = {
    ".git", ".github", "node_modules", "intermediate", "binaries", "saved", "deriveddatacache",
    ".godot", ".import", "__pycache__", "venv", ".venv", "site-packages", "vendor", "thirdparty",
    "third_party", "bower_components", "dist", "build", ".next", ".gradle", ".idea", ".vs",
}
SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "composer.lock", "poetry.lock", "cargo.lock"}
SKIP_SUFFIXES = (".min.js", ".min.css", ".map", ".lock")  # generated files: never counted
# Docs/text files: kept out of the language chart, but their lines count toward TOTAL LINES.
LINES_ONLY_SUFFIXES = (".md", ".markdown", ".mdx", ".txt", ".svg", ".csv", ".log")
LINES_ONLY = "\0lines-only"


def classify(path):
    """(language, is_code, is_header) for a file path, None to ignore it, ('Other', False, False) if unknown."""
    parts = path.split("/")
    if not parts or any(d.lower() in SCAN_SKIP_DIRS for d in parts[:-1]):
        return None
    fname = parts[-1].lower()
    ext = os.path.splitext(fname)[1]
    if fname in SKIP_NAMES or fname.endswith(SKIP_SUFFIXES):
        return None
    if fname.endswith(LINES_ONLY_SUFFIXES):
        return (LINES_ONLY, False, False) if COUNT_ALL_LINES else None
    if ext == ".h":
        return "C", True, True  # resolved to C or C++ later
    if fname in CODE_NAMES:
        return CODE_NAMES[fname], True, False
    if ext in CODE_EXT:
        return CODE_EXT[ext], True, False
    if ext in DATA_EXT:
        return DATA_EXT[ext], False, False
    return "Other", False, False


def count_lines(data):
    if COUNT_ALL_LINES:
        return len(data.splitlines())
    return sum(1 for line in data.splitlines() if line.strip())


def finish_scan(langs, loc, header_bytes, header_lines):
    """.h belongs to C++ when the repo has other C++ code (Unreal, etc.), else C."""
    if header_bytes:
        target = "C++" if "C++" in langs else "C"
        langs[target] = langs.get(target, 0) + header_bytes
        loc += header_lines
    return langs, loc


def scan_repo(owner, name):
    """Stream the repo tarball. Returns ({language: bytes}, lines_of_code, partial, note)."""
    url = f"{API}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/tarball"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "all-repository-languages-generator",
    })
    langs, loc, header_bytes, header_lines = {}, 0, 0, 0
    too_big = ignored = 0
    with urllib.request.urlopen(req, timeout=120) as resp, tarfile.open(fileobj=resp, mode="r|gz") as tar:
        for member in tar:
            if not member.isfile() or member.size == 0:
                continue
            rel = "/".join(member.name.split("/")[1:])  # drop the "owner-repo-sha/" prefix
            kind = classify(rel)
            if kind is None:
                ignored += 1
                continue
            lang, is_code, is_header = kind
            if member.size > MAX_FILE_BYTES or (lang == "Other" and member.size > 200_000):
                too_big += 1
                continue
            data = tar.extractfile(member).read()
            if b"\0" in data[:8192]:  # binary file (images, .uasset, .blend, ...): no lines to count
                continue
            lines = count_lines(data)
            if member.size > LARGE_FILE_NOTE:
                print(f"  large text file counted: {rel} ({member.size / 1e6:.1f} MB, {lines} lines)")
            if is_header:
                header_bytes += len(data)
                header_lines += lines
                continue
            if not is_code:  # JSON, XML, INI, docs, unknown text...: counted in TOTAL LINES, not in the chart
                if COUNT_ALL_LINES:
                    loc += lines
                continue
            langs[lang] = langs.get(lang, 0) + len(data)
            loc += lines
    langs, loc = finish_scan(langs, loc, header_bytes, header_lines)
    return langs, loc, False, f"{ignored} files in ignored folders/types, {too_big} oversized"


def list_tree(owner, name, branch):
    """File list of a repo's default branch, without downloading the files."""
    base = f"/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/git/trees/"
    ref = urllib.parse.quote(branch, safe="")
    tree = api_get(base + ref + "?recursive=1")
    entries = tree.get("tree", [])
    if tree.get("truncated"):  # giant repo: walk the top-level folders one by one, skipping Content/
        root = api_get(base + ref)
        entries = [e for e in root.get("tree", []) if e["type"] == "blob"]
        for e in root.get("tree", []):
            if e["type"] == "tree" and e["path"].lower() not in SCAN_SKIP_DIRS | {"content"}:
                sub = api_get(base + e["sha"] + "?recursive=1")
                entries += [dict(x, path=e["path"] + "/" + x["path"]) for x in sub.get("tree", [])]
    return entries


def scan_repo_tree(owner, name, branch):
    """For huge repos: sizes from the file list, lines from downloading only the code files."""
    entries = list_tree(owner, name, branch)
    langs, loc, header_bytes, header_lines = {}, 0, 0, 0
    to_fetch = []  # (size, sha, is_header, lang)
    for e in entries:
        size = int(e.get("size") or 0)
        if e["type"] != "blob" or size == 0 or size > MAX_FILE_BYTES:
            continue
        kind = classify(e["path"])
        if kind is None or kind[0] == "Other":
            continue
        lang, is_code, is_header = kind
        if not is_code:  # data/docs: only for the total line count
            if COUNT_ALL_LINES:
                to_fetch.append((size, e["sha"], False))
            continue
        if is_header:
            header_bytes += size
        else:
            langs[lang] = langs.get(lang, 0) + size
        to_fetch.append((size, e["sha"], is_header))
    to_fetch.sort(reverse=True)  # biggest files hold the most lines
    partial = len(to_fetch) > MAX_BLOB_FETCH
    for size, sha, is_header in to_fetch[:MAX_BLOB_FETCH]:
        try:
            blob = api_get(f"/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/git/blobs/{sha}")
            data = base64.b64decode(blob["content"]) if blob.get("encoding") == "base64" else blob["content"].encode()
        except Exception as exc:
            print(f"  could not read a file in {owner}/{name}: {exc}", file=sys.stderr)
            partial = True
            continue
        lines = count_lines(data)
        if is_header:
            header_lines += lines
        else:
            loc += lines
    langs, loc = finish_scan(langs, loc, header_bytes, header_lines)
    return langs, loc, partial, f"file-list scan, {min(len(to_fetch), MAX_BLOB_FETCH)} code files read"


def language_color(name):
    """Neon shade, stable per language."""
    shades = ["#6289b5", "#517bab", "#6b8fb9", "#4a719d", "#7597be", "#537eae"]
    return shades[sum((i + 1) * ord(ch) for i, ch in enumerate(name)) % len(shades)]


def make_svg(totals, repo_count, scanned_count, private_count, total_lines=0, lines_partial=False):
    entries = sorted(totals.items(), key=lambda item: (-item[1], item[0].lower()))
    language_count = len(entries)
    if len(entries) > MAX_LANGUAGES:  # fold the long tail into "Other"
        tail = entries[MAX_LANGUAGES - 1:]
        head = [e for e in entries[:MAX_LANGUAGES - 1] if e[0] != "Other"]
        other = sum(c for n, c in tail) + sum(c for n, c in entries[:MAX_LANGUAGES - 1] if n == "Other")
        entries = sorted(head + [("Other", other)], key=lambda item: (-item[1], item[0].lower()))
    total_bytes = sum(totals.values()) or 1
    font = "Segoe UI,Helvetica,Arial,sans-serif"
    mono = "Consolas,'Courier New',monospace"

    width, pad = 900, 40
    inner = width - pad * 2
    col_gap, row_h = 40, 52
    col_w = (inner - col_gap) // 2
    rows = max(1, (len(entries) + 1) // 2)
    list_top = 190
    height = list_top + rows * row_h + 56

    subtitle = f"{language_count} LANGUAGES  //  {scanned_count}/{repo_count} REPOSITORIES"
    if SHOW_PRIVATE_COUNT:
        subtitle += f"  //  {private_count} PRIVATE"

    p = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<defs>'
        '<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#0f1318"/><stop offset="1" stop-color="#171e25"/></linearGradient>'
        '<linearGradient id="accent" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0" stop-color="#527cad"/><stop offset="1" stop-color="#5881b0"/></linearGradient>'
        f'<clipPath id="barclip"><rect x="{pad}" y="118" width="{inner}" height="16" rx="8"/></clipPath>'
        '<filter id="glow" x="-20%" y="-20%" width="140%" height="140%">'
        '<feGaussianBlur stdDeviation="2.5" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>'
        '</defs>',
        f'<rect width="{width}" height="{height}" rx="20" fill="url(#bg)"/>',
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="20" fill="none" stroke="#42648c"/>',
    ]

    # Corner brackets (match the hero banner style)
    c, m = 22, 14
    for (x1, y1, dx, dy) in [(m, m, 1, 1), (width - m, m, -1, 1), (m, height - m, 1, -1), (width - m, height - m, -1, -1)]:
        p.append(
            f'<path d="M{x1} {y1 + dy * c} L{x1} {y1} L{x1 + dx * c} {y1}" '
            'fill="none" stroke="#527cad" stroke-opacity="0.55" stroke-width="2" stroke-linecap="round"/>'
        )

    # Header
    p += [
        f'<text x="{pad}" y="66" fill="#e6edf3" font-family="{font}" font-size="28" font-weight="800" letter-spacing="2">ALL REPOSITORY LANGUAGES</text>',
        f'<text x="{pad}" y="92" fill="#658bb7" font-family="{mono}" font-size="13" letter-spacing="1.5">{html.escape(subtitle)}</text>',
        f'<rect x="{pad}" y="104" width="64" height="3" rx="2" fill="url(#accent)"/>',
    ]
    if total_lines:
        p += [
            f'<text x="{width - pad}" y="62" text-anchor="end" fill="#e6edf3" font-family="{font}" font-size="26" font-weight="800">{total_lines:,}{"+" if lines_partial else ""}</text>',
            f'<text x="{width - pad}" y="84" text-anchor="end" fill="#658bb7" font-family="{mono}" font-size="11" letter-spacing="1.5">{"TOTAL LINES" if COUNT_ALL_LINES else "LINES OF CODE"}</text>',
        ]

    # Segmented overview bar
    p.append(f'<rect x="{pad}" y="118" width="{inner}" height="16" rx="8" fill="#1e2630"/>')
    if entries:
        p.append('<g clip-path="url(#barclip)" filter="url(#glow)">')
        x = float(pad)
        for name, count in entries:
            w = max(inner * count / total_bytes, 2.0)
            p.append(f'<rect x="{x:.2f}" y="118" width="{w:.2f}" height="16" fill="{language_color(name)}"/>')
            x += w
        p.append('</g>')
        # thin separators between segments
        x = float(pad)
        for name, count in entries[:-1]:
            x += max(inner * count / total_bytes, 2.0)
            p.append(f'<rect x="{x - 0.75:.2f}" y="118" width="1.5" height="16" fill="#0f1318"/>')

    # Language list
    if not entries:
        p.append(f'<text x="{pad}" y="{list_top + 20}" fill="#d5dbe2" font-family="{font}" font-size="16">No language data was returned by GitHub.</text>')
    else:
        for i, (name, count) in enumerate(entries):
            col, row = i // rows, i % rows
            x = pad + col * (col_w + col_gap)
            y = list_top + row * row_h
            pct = count / total_bytes * 100
            color = language_color(name)
            label = html.escape(name if len(name) <= 24 else name[:21] + "…")
            fill_w = max(col_w * pct / 100, 3)
            p += [
                f'<circle cx="{x + 6}" cy="{y - 5}" r="5" fill="{color}" filter="url(#glow)"/>',
                f'<text x="{x + 20}" y="{y}" fill="#f4f6f8" font-family="{font}" font-size="16" font-weight="600">{label}</text>',
                f'<text x="{x + col_w}" y="{y}" text-anchor="end" fill="#d8dee4" font-family="{mono}" font-size="15" font-weight="700">{pct:.1f}%</text>',
                f'<rect x="{x}" y="{y + 12}" width="{col_w}" height="6" rx="3" fill="#1e2630"/>',
                f'<rect x="{x}" y="{y + 12}" width="{fill_w:.2f}" height="6" rx="3" fill="{color}"/>',
            ]

    p.append(
        f'<text x="{width - pad}" y="{height - 24}" text-anchor="end" fill="#4e77a6" font-family="{mono}" '
        'font-size="11" letter-spacing="1">SOURCE: REPOSITORY SCAN  //  AUTO-UPDATED DAILY</text>'
    )
    p.append("</svg>")
    return "\n".join(p)


def main():
    if not TOKEN:
        raise RuntimeError(
            "Missing LANGUAGE_SCAN_TOKEN secret. Add a fine-grained PAT with "
            "Metadata: read and Contents: read access to all repositories owned by this account."
        )

    print(f"Authenticating and scanning repositories owned by {USERNAME}...")
    user = api_get("/user")
    actual = user.get("login", "")
    if actual.lower() != USERNAME.lower():
        raise RuntimeError(
            f"Token belongs to '{actual}', but GITHUB_USERNAME is '{USERNAME}'. "
            "Create the token while signed in to the target account."
        )

    repos = get_owned_repositories()
    if EXCLUDE_FORKS:
        repos = [r for r in repos if not r.get("fork")]
    if not repos:
        raise RuntimeError("GitHub returned zero owned repositories. Check token repository access.")

    totals, scanned, private_count, failed = {}, 0, 0, []
    total_lines, partial_repos = 0, []
    for repo in repos:
        full = repo.get("full_name", "")
        if not full or "/" not in full:
            continue
        is_private = bool(repo.get("private"))
        private_count += int(is_private)
        owner, name = full.split("/", 1)
        scan = None
        if int(repo.get("size") or 0) <= MAX_REPO_KB:
            try:
                scan = scan_repo(owner, name)
            except Exception as exc:  # no Contents permission, empty repo, network...
                print(f"Full scan failed for {full} ({exc}).", file=sys.stderr)
        if scan is None and repo.get("default_branch"):
            try:
                scan = scan_repo_tree(owner, name, repo["default_branch"])
            except Exception as exc:
                print(f"File-list scan failed for {full} ({exc}); using GitHub language data.", file=sys.stderr)
        if scan is not None:
            languages, repo_lines, repo_partial, note = scan
            total_lines += repo_lines
            if repo_partial:
                partial_repos.append(f"{full} (some files not read)")
            print(f"Scanned {full} ({'private' if is_private else 'public'}): {repo_lines} lines of code; {note}")
        else:
            partial_repos.append(f"{full} (no line count)")
            path = f"/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/languages"
            try:
                languages = api_get(path)
            except Exception as exc:  # keep going; report at the end
                failed.append(full)
                print(f"ERROR scanning {full}: {exc}", file=sys.stderr)
                continue
            if "C++" not in languages and repo.get("default_branch"):
                try:
                    cpp = unreal_cpp_bytes(owner, name, repo["default_branch"])
                except Exception as exc:  # empty repo, no access, etc.: just skip the fallback
                    cpp = 0
                    print(f"C++ fallback skipped for {full}: {exc}", file=sys.stderr)
                if cpp:
                    languages = dict(languages, **{"C++": cpp})
                    print(f"Unreal C++ detected in {full}: {cpp} bytes")
            print(f"Scanned {full} ({'private' if is_private else 'public'}): {len(languages)} languages (no line count)")
        scanned += 1
        for language, byte_count in languages.items():
            totals[language] = totals.get(language, 0) + int(byte_count)

    if partial_repos:
        print("WARNING: line counts incomplete for: " + "; ".join(partial_repos), file=sys.stderr)
    if failed:
        print(f"WARNING: {len(failed)} repositories could not be scanned: {', '.join(failed)}", file=sys.stderr)
    if not scanned:
        raise RuntimeError("No repositories scanned successfully; refusing to publish an empty chart.")

    OUTPUT.write_text(make_svg(totals, len(repos), scanned, private_count, total_lines, bool(partial_repos)), encoding="utf-8")
    print(
        f"SUCCESS: {OUTPUT}; {len(totals)} languages; {scanned}/{len(repos)} repos scanned; "
        f"{private_count} private repos visible to token; {total_lines} lines of code; {len(partial_repos)} repos with incomplete line counts."
    )


if __name__ == "__main__":
    main()
