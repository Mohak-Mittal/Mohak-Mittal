#!/usr/bin/env python3
"""Fill github_stats.svg, git_activity.svg and trophies.svg with real GitHub data."""
import datetime as dt
import json
import os
import re
import urllib.request
from pathlib import Path

USER = os.environ.get("GITHUB_USERNAME", "Mohak-Mittal")
# Owner's token (sees private repos/contributions); falls back to the default Actions token.
TOKEN = os.environ.get("LANGUAGE_SCAN_TOKEN", "").strip() or os.environ["GITHUB_TOKEN"]


def gql(query, **variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {TOKEN}", "User-Agent": "live-svgs"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.load(r)
    if body.get("errors"):
        raise RuntimeError(body["errors"])
    return body["data"]


def fetch():
    user = gql("""query($u:String!){user(login:$u){followers{totalCount}
      contributionsCollection{totalCommitContributions contributionYears}}}""", u=USER)["user"]
    cc = user["contributionsCollection"]
    days = {}
    for year in cc["contributionYears"]:
        cal = gql("""query($u:String!,$f:DateTime!,$t:DateTime!){user(login:$u){
          contributionsCollection(from:$f,to:$t){contributionCalendar{weeks{
          contributionDays{date contributionCount}}}}}}""",
                  u=USER, f=f"{year}-01-01T00:00:00Z", t=f"{year}-12-31T23:59:59Z")
        for week in cal["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]:
            for d in week["contributionDays"]:
                days[dt.date.fromisoformat(d["date"])] = d["contributionCount"]
    repos, repos_all, stars, cursor = 0, 0, 0, None
    while True:
        page = gql("""query($u:String!,$c:String){user(login:$u){repositories(first:100,after:$c,
          ownerAffiliations:OWNER,isFork:false){totalCount
          nodes{stargazerCount isPrivate} pageInfo{hasNextPage endCursor}}}}""", u=USER, c=cursor)["user"]["repositories"]
        repos_all = page["totalCount"]  # public + private, no forks
        repos += sum(not n["isPrivate"] for n in page["nodes"])  # public only (trophies.svg)
        stars += sum(n["stargazerCount"] for n in page["nodes"] if not n["isPrivate"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    return {"days": days, "repos": repos, "repos_all": repos_all, "stars": stars,
            "followers": user["followers"]["totalCount"], "commits": cc["totalCommitContributions"]}


def streaks(days, today):
    best = run = (0, None, None)
    for day in sorted(d for d in days if d <= today):
        if days[day]:
            run = (run[0] + 1, run[1] or day, day)
            best = max(best, run, key=lambda s: s[0])
        elif day != today:  # an empty today does not break the streak yet
            run = (0, None, None)
    return run, best


def span(a, b):
    return f"{a:%b %d, %Y} - {b:%b %d, %Y}" if a else "No active streak"


def swap(pattern, values, text):
    """Replace the middle group of successive matches with the given values."""
    it = iter(values)
    text, n = re.subn(pattern, lambda m: m[1] + str(next(it)) + m[2], text)
    if n != len(values):
        raise RuntimeError(f"SVG layout changed: expected {len(values)} matches, got {n}")
    return text


def chart(days, today):
    last = [today - dt.timedelta(days=i) for i in range(13, -1, -1)]
    vals = [days.get(d, 0) for d in last]
    top = max(5, -(-max(vals) // 5) * 5)
    pts = [(100 + i * 680 / 13, 220 - v * 130 / top) for i, v in enumerate(vals)]
    out = ['<g id="linechart" font-family="Consolas, monospace" fill="#ffffff" font-size="11">']
    for i in range(6):
        y = 220 - i * 26
        out.append(f'<line x1="100" y1="{y}" x2="780" y2="{y}" stroke="#ffffff" opacity="0.15"/>'
                   f'<text x="86" y="{y + 4}" text-anchor="end">{top * i // 5}</text>')
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    out.append(f'<polyline points="{line}" fill="none" stroke="#00d4ff" stroke-width="3" filter="url(#glow3)"/>')
    for (x, y), day, v in zip(pts, last, vals):
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#c084fc"><title>{v}</title></circle>'
                   f'<text x="{x:.1f}" y="240" text-anchor="middle">{day:%d/%m}</text>')
    return "\n".join(out) + "\n</g>\n\n    "


def update(data, today):
    days = data["days"]
    total = sum(days.values())
    cur, best = streaks(days, today)
    first = min((d for d in days if days[d]), default=today)

    p = Path("github_stats.svg")
    s = p.read_text(encoding="utf-8")
    s = swap(r'(font-size="46"[^>]*>)[^<]*(</text>)', [total, best[0]], s)
    s = swap(r'(fill="#7dd3fc">)[^<]*(</text>)', [cur[0]], s)
    s = swap(r'(opacity="0.85">)[^<]*(</text>)',
             [f"{first:%b %d, %Y} - Present", span(cur[1], cur[2]), span(best[1], best[2])], s)
    p.write_text(s, encoding="utf-8")

    p = Path("git_activity.svg")
    s = p.read_text(encoding="utf-8")
    a, b = s.index('<g id="linechart"'), s.index("<!-- 4 stat category chips")
    s = s[:a] + chart(days, today) + s[b:]
    s = re.sub(r"(Real commits, real repos[^<]*|Daily contributions, last 14 days)", "Daily contributions, last 14 days", s)
    for word, value in (("Repos", data["repos_all"]), ("Commits", data["commits"]),
                        ("Stars", data["stars"]), ("Streak", cur[0])):
        s = swap(rf'(>)(?:\d+ )?{word}(</text>)', [f"{value} {word}"], s)
    p.write_text(s, encoding="utf-8")

    p = Path("trophies.svg")
    s = p.read_text(encoding="utf-8")
    s = swap(r'(y="68" font-size="34" text-anchor="middle">)[^<]*(</text>)', ["💾", "📁", "⭐", "👥"], s)
    s = swap(r'(y="118"[^>]*>)[^<]*(</text>)',
             [f"{total} Total", f'{data["repos"]} Repos', f'{data["stars"]} Stars', f'{data["followers"]} Followers'], s)
    s = swap(r'(y="140"[^>]*>)[^<]*(</text>)', ["Contributions", "Public, own", "Earned on", "On"], s)
    s = swap(r'(y="154"[^>]*>)[^<]*(</text>)', ["all time", "(no forks)", "public repos", "GitHub"], s)
    p.write_text(s, encoding="utf-8")


if __name__ == "__main__":
    update(fetch(), dt.datetime.now(dt.timezone.utc).date())
