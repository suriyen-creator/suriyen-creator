#!/usr/bin/env python3
"""Render TokyoNight terminal-style GitHub profile cards as static SVGs.

Every card is written twice: NAME.svg (TokyoNight Night) and NAME-light.svg
(TokyoNight Day), so the README can switch on the viewer's color scheme.

  profile    avatar, name, bio and top languages
  stats      key numbers in a fastfetch-like layout
  streak     all-time total plus current and longest daily streak
  heatmap    contribution calendar for the last year
  languages  language share across public, non-fork repositories
  projects   pinned repositories (or the most recently pushed ones)
  activity   recent public GitHub events as a log
  toolbox    tools listed in scripts/toolbox.json
  fastfetch  fortune + fastfetch-style intro from scripts/fastfetch.json
  detect     YOLO-style detection boxes over the avatar (scripts/detections.json)
  clock      commit punchcard: weekday x hour of the user's own commits
  commits    latest commit messages across public repositories

Standard library only. Needs a token in GITHUB_TOKEN or GH_TOKEN;
the Actions-provided token is enough for public data.

  GH_TOKEN="$(gh auth token)" python3 scripts/generate_cards.py --user suriyen-creator
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
import re
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

API = "https://api.github.com"
FONT = "'JetBrains Mono','Fira Code','Cascadia Code','SF Mono',Consolas,'Liberation Mono',Menlo,monospace"
PROMPT_HOST = "suriyen@workstation"
# Commit times are shown in the owner's local time (Thailand, UTC+7, no DST).
TIMEZONE = timezone(timedelta(hours=7), "ICT")
WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
LEVEL_KEYS = ("NONE", "FIRST_QUARTILE", "SECOND_QUARTILE", "THIRD_QUARTILE", "FOURTH_QUARTILE")


@dataclass(frozen=True)
class Theme:
    suffix: str
    dark: bool
    bg: str
    bg_dark: str
    line: str
    fg: str
    fg_dim: str
    comment: str
    blue: str
    cyan: str
    magenta: str
    green: str
    yellow: str
    red: str
    orange: str
    levels: tuple  # heatmap colors, in LEVEL_KEYS order

    def level(self, key: str) -> str:
        return self.levels[LEVEL_KEYS.index(key)] if key in LEVEL_KEYS else self.levels[0]


NIGHT = Theme(
    suffix="", dark=True,
    bg="#1a1b26", bg_dark="#16161e", line="#292e42",
    fg="#c0caf5", fg_dim="#a9b1d6", comment="#565f89",
    blue="#7aa2f7", cyan="#7dcfff", magenta="#bb9af7", green="#9ece6a",
    yellow="#e0af68", red="#f7768e", orange="#ff9e64",
    levels=("#232433", "#2e3c64", "#3d59a1", "#7aa2f7", "#7dcfff"),
)
DAY = Theme(
    suffix="-light", dark=False,
    bg="#e1e2e7", bg_dark="#d0d5e3", line="#c4c8da",
    fg="#3760bf", fg_dim="#6172b0", comment="#848cb5",
    blue="#2e7de9", cyan="#007197", magenta="#9854f1", green="#587539",
    yellow="#8c6c3e", red="#f52a65", orange="#b15c00",
    levels=("#d3d6e4", "#aac0f0", "#6f9cec", "#2e7de9", "#1d4fa8"),
)
THEMES = (NIGHT, DAY)

QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    id
    login
    name
    bio
    websiteUrl
    location
    avatarUrl(size: 320)
    createdAt
    followers { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    pinnedItems(first: 6, types: REPOSITORY) {
      nodes {
        ... on Repository {
          name description stargazerCount pushedAt
          primaryLanguage { name color }
        }
      }
    }
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER, privacy: PUBLIC,
                 isFork: false, orderBy: {field: PUSHED_AT, direction: DESC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        name description stargazerCount pushedAt
        primaryLanguage { name color }
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name color } }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays { date weekday contributionCount contributionLevel }
        }
      }
    }
  }
}
"""

# The owner's own commits (author filter drops bot commits) on recently pushed public repos.
COMMITS_QUERY = """
query($login: String!, $id: ID!, $since: GitTimestamp!) {
  user(login: $login) {
    repositories(first: 10, ownerAffiliations: OWNER, privacy: PUBLIC, isFork: false,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        name
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, since: $since, author: {id: $id}) {
                nodes { committedDate messageHeadline abbreviatedOid }
              }
            }
          }
        }
      }
    }
  }
}
"""

# ---------------------------------------------------------------- fetching


def _request(url: str, token: str, body: bytes | None = None) -> object:
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "User-Agent": "profile-cards-generator",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def graphql(token: str, variables: dict, query: str = QUERY, required: bool = True) -> dict | None:
    """Run a query and return data.user. Exits on failure unless required=False (then None)."""
    body = json.dumps({"query": query, "variables": variables}).encode()
    problem = None
    try:
        payload = _request(f"{API}/graphql", token, body)
    except urllib.error.HTTPError as err:
        problem = f"GitHub API returned HTTP {err.code}: {err.read().decode(errors='replace')[:300]}"
    except urllib.error.URLError as err:
        problem = f"GitHub API unreachable ({err})"
    else:
        if payload.get("errors"):
            problem = f"GitHub API error: {payload['errors'][0].get('message')}"
        elif not payload.get("data", {}).get("user"):
            problem = f"User {variables['login']!r} not found"
    if problem:
        if required:
            sys.exit(problem)
        print(f"warning: {problem}", file=sys.stderr)
        return None
    return payload["data"]["user"]


def rest(token: str, path: str) -> object | None:
    """GET a REST endpoint; None on failure so one flaky endpoint cannot block the other cards."""
    try:
        return _request(f"{API}{path}", token)
    except urllib.error.URLError as err:
        print(f"warning: GET {path} failed ({err})", file=sys.stderr)
        return None


def fetch(login: str, token: str) -> dict:
    user = graphql(token, {"login": login, "cursor": None})
    repos = user["repositories"]
    nodes = list(repos["nodes"])
    while repos["pageInfo"]["hasNextPage"]:
        page = graphql(token, {"login": login, "cursor": repos["pageInfo"]["endCursor"]})
        repos = page["repositories"]
        nodes.extend(repos["nodes"])
    user["repositories"]["nodes"] = nodes
    user["allDays"] = all_time_days(login, token, user["createdAt"])
    user["avatarData"] = avatar_data_uri(user["avatarUrl"])
    user["events"] = rest(token, f"/users/{login}/events/public?per_page=100")
    user["commits"] = own_commits(login, token, user["id"])
    return user


def own_commits(login: str, token: str, user_id: str) -> list | None:
    """The user's commits from the last year as [{repo, at, msg, sha}], newest first."""
    since = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = graphql(token, {"login": login, "id": user_id, "since": since}, COMMITS_QUERY, required=False)
    if data is None:
        return None
    commits = []
    for repo in data["repositories"]["nodes"]:
        target = (repo.get("defaultBranchRef") or {}).get("target") or {}
        for node in (target.get("history") or {}).get("nodes", []):
            commits.append(
                {
                    "repo": repo["name"],
                    "at": datetime.fromisoformat(node["committedDate"].replace("Z", "+00:00")),
                    "msg": node["messageHeadline"],
                    "sha": node["abbreviatedOid"],
                }
            )
    return sorted(commits, key=lambda c: c["at"], reverse=True)


def all_time_days(login: str, token: str, created_at: str) -> dict[date, int]:
    """Daily contribution counts since the account was created (one calendar per year)."""
    created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    parts = []
    for year in range(created.year, now.year + 1):
        start = max(datetime(year, 1, 1, tzinfo=timezone.utc), created)
        end = min(datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc), now)
        parts.append(
            f'y{year}: contributionsCollection(from: "{start.strftime(stamp)}", to: "{end.strftime(stamp)}") '
            "{ contributionCalendar { weeks { contributionDays { date contributionCount } } } }"
        )
    query = "query($login: String!) { user(login: $login) { " + " ".join(parts) + " } }"
    years = graphql(token, {"login": login}, query)
    days: dict[date, int] = {}
    for collection in years.values():
        for week in collection["contributionCalendar"]["weeks"]:
            for day in week["contributionDays"]:
                days[date.fromisoformat(day["date"])] = day["contributionCount"]
    return days


def avatar_data_uri(url: str) -> str | None:
    """Embed the avatar: images inside an SVG shown via <img> cannot load external URLs."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "profile-cards-generator"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            mime = resp.headers.get_content_type()
            data = resp.read()
    except urllib.error.URLError as err:
        print(f"warning: avatar not embedded ({err})", file=sys.stderr)
        return None
    if not mime.startswith("image/"):
        return None
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


# ---------------------------------------------------------------- pure helpers


def _rgb(color: str) -> tuple:
    return tuple(int(color.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))


def luminance(color: str) -> float:
    lin = [c / 255 / 12.92 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in _rgb(color)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def readable(color: str, t: Theme, minimum: float = 3.0) -> str:
    """Tint (dark theme) or shade (light theme) a language color until it stands out on the card."""
    target = (255, 255, 255) if t.dark else (0, 0, 0)
    for _ in range(40):  # 5% steps toward white or black
        if contrast(color, t.bg) >= minimum:
            break
        color = "#{:02x}{:02x}{:02x}".format(*(round(c + (g - c) * 0.05) for c, g in zip(_rgb(color), target)))
    return color


def uptime(created_at: str, today: date) -> str:
    created = datetime.fromisoformat(created_at.replace("Z", "+00:00")).date()
    months = (today.year - created.year) * 12 + (today.month - created.month)
    if today.day < created.day:
        months -= 1
    if months <= 0:
        return f"{(today - created).days}d"
    years, months = divmod(months, 12)
    return f"{years}y {months}mo" if years else f"{months}mo"


def compute_streaks(days: dict[date, int], today: date) -> dict:
    active = sorted(d for d, n in days.items() if n > 0)
    longest, longest_range, run, run_start = 0, None, 0, None
    for d in sorted(days):
        if days[d] > 0:
            run_start = d if run == 0 else run_start
            run += 1
            if run > longest:
                longest, longest_range = run, (run_start, d)
        else:
            run = 0
    # Today does not break the streak until it is over.
    end = today if days.get(today, 0) > 0 else today - timedelta(days=1)
    current, start = 0, end
    while days.get(start, 0) > 0:
        current += 1
        start -= timedelta(days=1)
    return {
        "total": sum(days.values()),
        "first": active[0] if active else None,
        "last": active[-1] if active else None,
        "current": current,
        "current_range": (start + timedelta(days=1), end) if current else None,
        "longest": longest,
        "longest_range": longest_range,
    }


def language_totals(user: dict) -> list:
    """[(name, bytes, color), ...] across public non-fork repos, largest first."""
    totals: dict[str, list] = {}
    for repo in user["repositories"]["nodes"]:
        for edge in repo["languages"]["edges"]:
            entry = totals.setdefault(edge["node"]["name"], [0, edge["node"]["color"]])
            entry[0] += edge["size"]
    ranked = sorted(totals.items(), key=lambda kv: kv[1][0], reverse=True)
    return [(name, size, color) for name, (size, color) in ranked]


def pick_projects(user: dict, limit: int = 6) -> list:
    pinned = [n for n in user.get("pinnedItems", {}).get("nodes", []) if n]
    if pinned:
        return pinned[:limit]
    # Repositories are already ordered by last push.
    return [r for r in user["repositories"]["nodes"] if r["name"] != user["login"]][:limit]


def _event_kind(event: dict) -> str | None:
    kind, payload = event.get("type"), event.get("payload") or {}
    action = payload.get("action", "")
    if kind == "PushEvent":
        return "push"
    if kind == "CreateEvent":
        return {"repository": "new repo", "branch": "branch", "tag": "tag"}.get(payload.get("ref_type"))
    if kind == "PullRequestEvent":
        merged = action == "closed" and (payload.get("pull_request") or {}).get("merged")
        return "pr merged" if merged else f"pr {action}".strip()
    if kind == "IssuesEvent":
        return f"issue {action}".strip()
    return {
        "IssueCommentEvent": "comment",
        "PullRequestReviewEvent": "review",
        "WatchEvent": "star",
        "ForkEvent": "fork",
        "ReleaseEvent": "release",
        "PublicEvent": "open-sourced",
    }.get(kind)


def summarize_events(events: list, login: str, limit: int = 6) -> list:
    """Newest `limit` (day, kind, repo, count) groups, returned oldest first like `tail`."""
    groups: dict[tuple, int] = {}
    for event in events:
        repo = (event.get("repo") or {}).get("name", "")
        kind = _event_kind(event)
        if not kind or not repo or repo == f"{login}/{login}":
            continue
        if repo.startswith(f"{login}/"):
            repo = repo.split("/", 1)[1]
        key = (event.get("created_at", "")[:10], kind, repo)
        groups[key] = groups.get(key, 0) + 1  # dicts keep first-seen (newest) order
    newest = list(groups.items())[:limit]
    return [(day, kind, repo, count) for (day, kind, repo), count in reversed(newest)]


def load_toolbox(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not all(isinstance(v, list) for v in data.values()):
        sys.exit(f"{path} must map category names to lists of tool names")
    return data


def _fmt(day: date) -> str:
    return day.strftime("%b %d")


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def load_json(path: Path) -> object | None:
    """Optional config file: None when it does not exist."""
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def commit_punchcard(commits: list, tz: timezone = TIMEZONE) -> list[list[int]]:
    """7x24 grid of commit counts: grid[weekday][hour], Sunday = 0, in local time."""
    grid = [[0] * 24 for _ in range(7)]
    for commit in commits:
        local = commit["at"].astimezone(tz)
        grid[(local.weekday() + 1) % 7][local.hour] += 1
    return grid


# (label, first hour, last hour exclusive); night owl wraps past midnight.
CHRONOTYPES = (("early bird", 5, 11), ("day shift", 11, 17), ("evening", 17, 23), ("night owl", 23, 29))


def chronotype(grid: list[list[int]]) -> tuple[str, int, int, int] | None:
    """(label, percent, start hour, end hour) of the busiest time-of-day band, None without commits."""
    hours = [sum(row[h] for row in grid) for h in range(24)]
    total = sum(hours)
    if not total:
        return None
    label, start, end = max(CHRONOTYPES, key=lambda c: sum(hours[h % 24] for h in range(c[1], c[2])))
    share = sum(hours[h % 24] for h in range(start, end))
    return label, round(100 * share / total), start, end % 24


def recent_commits(commits: list, login: str, limit: int = 6) -> list:
    """Newest commits outside the profile repository."""
    return [c for c in commits if c["repo"] != login][:limit]


COMMIT_TYPE = re.compile(r"^(\w+)(\([^)]*\))?!?:\s")
COMMIT_TYPES = {"feat", "fix", "docs", "chore", "refactor", "perf", "test", "style", "build", "ci", "revert"}


def commit_type(message: str) -> str | None:
    """Conventional-commit type ('feat', 'fix', ...) or None for any other message."""
    match = COMMIT_TYPE.match(message)
    kind = match.group(1).lower() if match else None
    return kind if kind in COMMIT_TYPES else None


def _indent(text: str, font_size: int) -> float:
    """Leading spaces as an x offset: renderers may drop leading (even non-breaking) spaces."""
    return round((len(text) - len(text.lstrip(" "))) * font_size * 0.6, 1)


def detection_summary(detections: list) -> str:
    """'1 developer, 1 face, 2 hands' in first-seen order, like the Ultralytics log line."""
    counts: dict[str, int] = {}
    for det in detections:
        counts[det["label"]] = counts.get(det["label"], 0) + 1
    return ", ".join(f"{n} {label}{'s' if n > 1 else ''}" for label, n in counts.items())


def wrap_list(value: str, limit: int, sep: str = " · ") -> list[str]:
    """Wrap a 'a · b · c' value into lines of at most `limit` chars, breaking only at separators."""
    lines: list[str] = []
    for part in value.split(sep):
        if lines and len(lines[-1]) + len(sep) + len(part) <= limit:
            lines[-1] += sep + part
        else:
            lines.append(part)
    return lines


def mix(a: str, b: str, f: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(round(x + (y - x) * f) for x, y in zip(_rgb(a), _rgb(b))))


# ---------------------------------------------------------------- drawing


def window(t: Theme, width: int, height: int, title: str, label: str, body: str, css: str = "", desc: str = "") -> str:
    """Terminal window chrome around a card body.

    `label` becomes the SVG <title>, `desc` a plain-text summary of the data for screen readers.
    """
    desc = " ".join((desc or label).split())
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="card-title card-desc">
<title id="card-title">{escape(label)}</title>
<desc id="card-desc">{escape(desc)}</desc>
<style>
text {{ font-family: {FONT}; }}
.tb {{ font-size: 12px; fill: {t.comment}; }}
.p {{ font-size: 13px; fill: {t.fg}; }}
.cur {{ animation: blink 1.1s steps(1) infinite; }}
@keyframes blink {{ 50% {{ opacity: 0; }} }}
@keyframes fade {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
{css}
@media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
</style>
<clipPath id="win"><rect width="{width}" height="{height}" rx="10"/></clipPath>
<g clip-path="url(#win)">
<rect width="{width}" height="{height}" fill="{t.bg}"/>
<rect width="{width}" height="30" fill="{t.bg_dark}"/>
<rect y="30" width="{width}" height="1" fill="{t.line}"/>
</g>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="9.5" fill="none" stroke="{t.line}"/>
<circle cx="18" cy="15" r="5" fill="{t.red}"/>
<circle cx="35" cy="15" r="5" fill="{t.yellow}"/>
<circle cx="52" cy="15" r="5" fill="{t.green}"/>
<text class="tb" x="{width / 2:g}" y="19" text-anchor="middle">{escape(title)}</text>
{body}
</svg>
"""


def prompt(t: Theme, x: int, y: int, command: str) -> str:
    """A shell prompt line followed by a blinking block cursor."""
    text = (
        f'<text class="p" x="{x}" y="{y}">'
        f'<tspan fill="{t.green}">{PROMPT_HOST}</tspan><tspan fill="{t.fg}">:</tspan>'
        f'<tspan fill="{t.blue}">~</tspan><tspan fill="{t.fg}">$ {escape(command)}</tspan></text>'
    )
    # Monospace advance is ~0.6em; the cursor sits one cell after the command.
    cursor_x = x + round((len(PROMPT_HOST) + 3 + len(command) + 1) * 13 * 0.6)
    return text + f'\n<rect class="cur" x="{cursor_x}" y="{y - 11}" width="8" height="14" fill="{t.fg_dim}"/>'


def chip(t: Theme, x: int, y: int, label: str, dot: str) -> tuple[str, int]:
    """Rounded tag with a colored dot; y is the top edge. Returns (svg, width)."""
    w = round(30 + len(label) * 7.4)
    svg = (
        f'<g class="chip"><rect x="{x}" y="{y}" width="{w}" height="24" rx="12" fill="{t.bg_dark}" stroke="{t.line}"/>'
        f'<circle cx="{x + 14}" cy="{y + 12}" r="4" fill="{dot}"/>'
        f'<text class="c" x="{x + 24}" y="{y + 16}">{escape(label)}</text></g>'
    )
    return svg, w


CHIP_CSS = ".c {{ font-size: 12px; fill: {fg_dim}; }}\n.chip {{ animation: fade .5s ease-out both; }}"

# ---------------------------------------------------------------- cards


def profile_card(user: dict, t: Theme) -> str:
    width, height = 1000, 196
    cx, cy, r = 76, 130, 40
    if user.get("avatarData"):
        avatar = (
            f'<clipPath id="av"><circle cx="{cx}" cy="{cy}" r="{r}"/></clipPath>'
            f'<image href="{user["avatarData"]}" x="{cx - r}" y="{cy - r}" width="{2 * r}" height="{2 * r}" clip-path="url(#av)"/>'
        )
    else:
        avatar = (
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{t.bg_dark}"/>'
            f'<text x="{cx}" y="{cy + 10}" text-anchor="middle" font-size="28" fill="{t.blue}">{escape(user["login"][0].upper())}</text>'
        )
    avatar += f'<circle class="ring" cx="{cx}" cy="{cy}" r="{r + 3}" fill="none" stroke="{t.blue}" stroke-width="2"/>'

    second = f'<tspan fill="{t.blue}">@{escape(user["login"])}</tspan>'
    bio = _short(user.get("bio") or "", 64)
    if bio:
        # Non-breaking spaces: SVG collapses ordinary leading whitespace in a tspan.
        second += f'<tspan fill="{t.comment}">&#160;&#160;·&#160;&#160;{escape(bio)}</tspan>'

    chips, x = [], 140
    for lang, _, color in language_totals(user)[:4]:
        svg, w = chip(t, x, 150, lang, readable(color or t.comment, t))
        chips.append(svg)
        x += w + 10

    side = []
    if user.get("websiteUrl"):
        site = user["websiteUrl"].split("://", 1)[-1].rstrip("/")
        side.append(f'<text class="sd" x="976" y="114" text-anchor="end" fill="{t.cyan}">{escape(site)}</text>')
    if user.get("location"):
        side.append(f'<text class="sd" x="976" y="140" text-anchor="end" fill="{t.comment}">{escape(user["location"])}</text>')

    body = "\n".join(
        [
            prompt(t, 24, 58, "whoami --verbose"),
            avatar,
            f'<text class="nm" x="140" y="116">{escape(user.get("name") or user["login"])}</text>',
            f'<text class="sub" x="140" y="140">{second}</text>',
            *chips,
            *side,
        ]
    )
    css = (
        f".nm {{ font-size: 30px; font-weight: 800; fill: {t.fg}; }}\n.sub, .sd {{ font-size: 13px; }}\n"
        + CHIP_CSS.format(fg_dim=t.fg_dim)
        + "\n.ring { animation: pulse 3.2s ease-in-out infinite; }\n@keyframes pulse { 50% { stroke-opacity: .35; } }"
    )
    langs = ", ".join(name for name, _, _ in language_totals(user)[:4])
    desc = f"{user.get('name') or user['login']} (@{user['login']}). {user.get('bio') or ''} Top languages: {langs or 'none yet'}."
    return window(t, width, height, f"{PROMPT_HOST}: ~", f"GitHub profile of {user['login']}", body, css, desc)


def stats_card(user: dict, t: Theme, today: date) -> str:
    repos = user["repositories"]
    contrib = user["contributionsCollection"]
    left = [
        ("stars", sum(r["stargazerCount"] for r in repos["nodes"])),
        ("commits (1y)", contrib["totalCommitContributions"]),
        ("pull requests", user["pullRequests"]["totalCount"]),
        ("issues", user["issues"]["totalCount"]),
    ]
    right = [
        ("contribs (1y)", contrib["contributionCalendar"]["totalContributions"]),
        ("public repos", repos["totalCount"]),
        ("followers", user["followers"]["totalCount"]),
        ("uptime", uptime(user["createdAt"], today)),
    ]
    rows = []
    for col, (items, x_label, x_value, color) in enumerate(((left, 24, 228, t.cyan), (right, 268, 471, t.magenta))):
        for i, (label, value) in enumerate(items):
            y = 92 + i * 26
            rows.append(
                f'<g class="row" style="animation-delay:{(col * 4 + i) * 70}ms">'
                f'<text class="k" x="{x_label}" y="{y}" fill="{color}">{escape(label)}</text>'
                f'<text class="v" x="{x_value}" y="{y}" text-anchor="end">{escape(str(value))}</text></g>'
            )
    body = "\n".join([prompt(t, 24, 58, "ghfetch --stats"), *rows])
    css = (
        f".k {{ font-size: 13px; }}\n.v {{ font-size: 14px; font-weight: 700; fill: {t.fg}; }}\n"
        ".row { animation: fade .45s ease-out both; }"
    )
    desc = ", ".join(f"{label}: {value}" for label, value in left + right)
    return window(t, 495, 195, f"{PROMPT_HOST}: ~/stats", f"GitHub stats for {user['login']}", body, css, desc)


def streak_card(user: dict, t: Theme, today: date) -> str:
    s = compute_streaks(user["allDays"], today)
    current_sub = (
        f"{_fmt(s['current_range'][0])} - {_fmt(s['current_range'][1])}"
        if s["current_range"]
        else (f"last: {_fmt(s['last'])}" if s["last"] else "-")
    )
    columns = [
        (s["total"], "contributions", t.blue, f"{s['first'].strftime('%b %d %Y')} - now" if s["first"] else "no activity yet"),
        (s["current"], "current streak", t.magenta, current_sub),
        (
            s["longest"],
            "longest streak",
            t.cyan,
            f"{_fmt(s['longest_range'][0])} - {_fmt(s['longest_range'][1])}" if s["longest_range"] else "-",
        ),
    ]
    parts = []
    for i, (value, label, color, sub) in enumerate(columns):
        x = 90 + i * 158
        parts.append(
            f'<g class="col" style="animation-delay:{i * 120}ms">'
            f'<text class="big" x="{x}" y="120" text-anchor="middle" fill="{color}">{value}</text>'
            f'<text class="lb" x="{x}" y="146" text-anchor="middle" fill="{color}">{label}</text>'
            f'<text class="dt" x="{x}" y="170" text-anchor="middle">{escape(sub)}</text></g>'
        )
    dividers = "".join(f'<rect x="{x}" y="82" width="1" height="96" fill="{t.line}"/>' for x in (169, 327))
    body = "\n".join([prompt(t, 24, 58, "streak --all-time"), dividers, *parts])
    css = (
        ".big { font-size: 32px; font-weight: 800; }\n.lb { font-size: 12px; }\n"
        f".dt {{ font-size: 11px; fill: {t.comment}; }}\n.col {{ animation: fade .5s ease-out both; }}"
    )
    desc = f"{s['total']} contributions in total, current streak {s['current']} days, longest streak {s['longest']} days."
    return window(t, 495, 195, f"{PROMPT_HOST}: ~/streak", f"Contribution streaks for {user['login']}", body, css, desc)


def heatmap_card(user: dict, t: Theme) -> str:
    calendar = user["contributionsCollection"]["contributionCalendar"]
    weeks = calendar["weeks"]
    cell, step, x0, y0 = 13, 17, 64, 100
    groups, months = [], []
    last_month, last_label_week = None, -10
    for w, week in enumerate(weeks):
        days = week["contributionDays"]
        month = days[0]["date"][:7]
        if month != last_month and w - last_label_week >= 3:
            label = datetime.strptime(month, "%Y-%m").strftime("%b")
            months.append(f'<text class="m" x="{x0 + w * step}" y="{y0 - 10}">{label}</text>')
            last_label_week = w
        last_month = month
        rects = "".join(
            f'<rect x="{x0 + w * step}" y="{y0 + day["weekday"] * step}" width="{cell}" height="{cell}" '
            f'rx="3" fill="{t.level(day["contributionLevel"])}"><title>{day["date"]}: {day["contributionCount"]}</title></rect>'
            for day in days
        )
        groups.append(f'<g class="wk" style="animation-delay:{w * 14}ms">{rects}</g>')

    weekdays = "".join(
        f'<text class="m" x="24" y="{y0 + d * step + 10}">{name}</text>' for d, name in ((1, "Mon"), (3, "Wed"), (5, "Fri"))
    )
    width = 1000
    footer_y = y0 + 7 * step + 22
    all_days = [d for wk in weeks for d in wk["contributionDays"]]
    best = max(all_days, key=lambda d: d["contributionCount"], default=None)
    summary = f"{calendar['totalContributions']} contributions in the last year"
    if best and best["contributionCount"]:
        summary += f"  ·  busiest day {_fmt(date.fromisoformat(best['date']))} ({best['contributionCount']})"
    legend_x = width - 24 - (5 * step + 34)
    legend = (
        f'<text class="m" x="{legend_x - 8}" y="{footer_y}" text-anchor="end">less</text>'
        + "".join(
            f'<rect x="{legend_x + i * step}" y="{footer_y - 11}" width="{cell}" height="{cell}" rx="3" fill="{c}"/>'
            for i, c in enumerate(t.levels)
        )
        + f'<text class="m" x="{legend_x + 5 * step + 4}" y="{footer_y}">more</text>'
    )
    body = "\n".join(
        [
            prompt(t, 24, 58, "git log --since='1 year ago' | heatmap"),
            *months,
            weekdays,
            *groups,
            f'<text class="s" x="24" y="{footer_y}">{escape(summary)}</text>',
            legend,
        ]
    )
    css = (
        f".m {{ font-size: 11px; fill: {t.comment}; }}\n.s {{ font-size: 12px; fill: {t.fg_dim}; }}\n"
        ".wk { animation: fade .5s ease-out both; }"
    )
    return window(
        t, width, footer_y + 22, f"{PROMPT_HOST}: ~/contributions", f"Contribution heatmap for {user['login']}", body, css,
        summary.replace("  ·  ", ", ") + ".",
    )


def languages_card(user: dict, t: Theme, top: int = 7) -> str:
    ranked = [(name, size, readable(color or t.comment, t)) for name, size, color in language_totals(user)]
    grand = sum(size for _, size, _ in ranked)
    shown = ranked[:top]
    rest = sum(size for _, size, _ in ranked[top:])
    if rest:
        shown.append(("Other", rest, t.comment))

    width, x0, bar_w = 1000, 24, 952
    parts, items = [], []
    if grand:
        x = float(x0)
        for i, (name, size, color) in enumerate(shown):
            w = bar_w * size / grand
            parts.append(f'<rect x="{x:.2f}" y="76" width="{w:.2f}" height="10" fill="{color}"/>')
            x += w
            cx, cy = x0 + (i % 4) * 238, 118 + (i // 4) * 28
            items.append(
                f'<circle cx="{cx + 5}" cy="{cy - 4}" r="5" fill="{color}"/>'
                f'<text class="n" x="{cx + 18}" y="{cy}">{escape(name)}</text>'
                f'<text class="pc" x="{cx + 214}" y="{cy}" text-anchor="end">{100 * size / grand:.1f}%</text>'
            )
        bar = (
            f'<clipPath id="bar"><rect x="{x0}" y="76" width="{bar_w}" height="10" rx="5"/></clipPath>'
            f'<g class="grow" clip-path="url(#bar)">{"".join(parts)}</g>'
        )
    else:
        bar = f'<text class="n" x="{x0}" y="90">no language data yet</text>'
    height = 118 + max((len(shown) + 3) // 4, 1) * 28 + 6
    body = "\n".join([prompt(t, 24, 58, f"linguist --by-bytes --top {top}"), bar, *items])
    css = (
        f".n {{ font-size: 13px; fill: {t.fg}; }}\n.pc {{ font-size: 13px; fill: {t.comment}; }}\n"
        ".grow { animation: grow 1s cubic-bezier(.2,.8,.2,1) both; transform-box: fill-box; transform-origin: left center; }\n"
        "@keyframes grow { from { transform: scaleX(0); } }"
    )
    desc = ", ".join(f"{name} {100 * size / grand:.1f}%" for name, size, _ in shown) if grand else "No language data yet."
    return window(t, width, height, f"{PROMPT_HOST}: ~/languages", f"Top languages for {user['login']}", body, css, desc)


def projects_card(user: dict, t: Theme) -> str:
    projects = pick_projects(user)
    # A description gets its own `# comment` line under the repo, so rows grow when any repo has one.
    step = 46 if any(r.get("description") for r in projects) else 26
    rows = []
    for i, repo in enumerate(projects):
        y = 92 + i * step
        lang = repo.get("primaryLanguage") or {}
        pushed = _fmt(date.fromisoformat(repo["pushedAt"][:10])) if repo.get("pushedAt") else "-"
        lang_svg = ""
        if lang.get("name"):
            lang_svg = (
                f'<circle cx="{575}" cy="{y - 4}" r="4" fill="{readable(lang.get("color") or t.comment, t)}"/>'
                f'<text class="l" x="586" y="{y}">{escape(lang["name"])}</text>'
            )
        desc = _short(repo.get("description") or "", 90)
        desc_svg = f'<text class="ds" x="256" y="{y + 19}"># {escape(desc)}</text>' if desc else ""
        rows.append(
            f'<g class="row" style="animation-delay:{i * 80}ms">'
            f'<text class="pm" x="24" y="{y}">drwxr-xr-x</text>'
            f'<text class="st" x="128" y="{y}">★ {repo["stargazerCount"]}</text>'
            f'<text class="dt" x="186" y="{y}">{pushed}</text>'
            f'<text class="nm" x="256" y="{y}">{escape(_short(repo["name"], 34))}</text>'
            f"{lang_svg}{desc_svg}</g>"
        )
    if not rows:
        rows.append(f'<text class="ds" x="24" y="92">no public repositories yet</text>')
    height = 92 + max(len(projects), 1) * step - (step - 26) // 2
    body = "\n".join([prompt(t, 24, 58, "ls -lt ~/projects"), *rows])
    css = (
        f".pm, .dt {{ font-size: 13px; fill: {t.comment}; }}\n.st {{ font-size: 13px; fill: {t.yellow}; }}\n"
        f".nm {{ font-size: 14px; font-weight: 700; fill: {t.blue}; }}\n"
        f".l {{ font-size: 13px; fill: {t.fg_dim}; }}\n.ds {{ font-size: 13px; fill: {t.comment}; }}\n"
        ".row { animation: fade .45s ease-out both; }"
    )
    desc = "; ".join(f"{r['name']}: {r.get('description') or 'no description'}" for r in projects) or "No public repositories yet."
    return window(t, 1000, height, f"{PROMPT_HOST}: ~/projects", f"Projects by {user['login']}", body, css, desc)


def activity_card(user: dict, t: Theme) -> str:
    lines = summarize_events(user.get("events") or [], user["login"])
    palette = {
        "push": t.green, "new repo": t.cyan, "branch": t.cyan, "tag": t.cyan,
        "comment": t.blue, "review": t.blue, "star": t.orange, "fork": t.orange,
        "release": t.red, "open-sourced": t.red,
    }
    rows = []
    for i, (day, kind, repo, count) in enumerate(lines):
        y = 92 + i * 24
        color = palette.get(kind) or (t.magenta if kind.startswith("pr") else t.yellow if kind.startswith("issue") else t.fg_dim)
        times = f'<tspan fill="{t.comment}">&#160;&#160;×{count}</tspan>' if count > 1 else ""
        rows.append(
            f'<g class="row" style="animation-delay:{i * 90}ms">'
            f'<text class="dt" x="24" y="{y}">[{day}]</text>'
            f'<text class="k" x="140" y="{y}" fill="{color}">{escape(kind)}</text>'
            f'<text class="r" x="290" y="{y}">{escape(_short(repo, 60))}{times}</text></g>'
        )
    if not rows:
        rows.append(f'<text class="dt" x="24" y="92">no public activity in the last 90 days</text>')
    height = 92 + max(len(lines), 1) * 24 + 2
    body = "\n".join([prompt(t, 24, 58, f"tail -n {len(lines) or 6} ~/.local/share/github/activity.log"), *rows])
    css = (
        f".dt {{ font-size: 13px; fill: {t.comment}; }}\n.k {{ font-size: 13px; }}\n"
        f".r {{ font-size: 13px; fill: {t.fg}; }}\n.row {{ animation: fade .45s ease-out both; }}"
    )
    desc = "; ".join(f"{day} {kind} {repo}" + (f" x{count}" if count > 1 else "") for day, kind, repo, count in lines)
    return window(
        t, 1000, height, f"{PROMPT_HOST}: ~/activity.log", f"Recent public activity of {user['login']}", body, css,
        desc or "No public activity in the last 90 days.",
    )


def toolbox_card(toolbox: dict, t: Theme) -> str:
    accents = (t.cyan, t.magenta, t.green, t.yellow, t.orange, t.blue)
    rows, y = [], 82
    for i, (category, tools) in enumerate(toolbox.items()):
        accent = accents[i % len(accents)]
        rows.append(f'<text class="cat" x="24" y="{y + 16}" fill="{accent}">{escape(category)}/</text>')
        x = 180
        for tool in tools:
            svg, w = chip(t, x, y, tool, accent)
            if x + w > 976 and x > 180:  # wrap onto the next line
                y += 32
                x = 180
                svg, w = chip(t, x, y, tool, accent)
            rows.append(svg)
            x += w + 10
        y += 36
    body = "\n".join([prompt(t, 24, 58, "ls ~/toolbox/*"), *rows])
    css = f".cat {{ font-size: 13px; font-weight: 700; }}\n" + CHIP_CSS.format(fg_dim=t.fg_dim)
    desc = "; ".join(f"{category}: {', '.join(tools)}" for category, tools in toolbox.items())
    return window(t, 1000, y + 6, f"{PROMPT_HOST}: ~/toolbox", "Toolbox", body, css, desc)


def fastfetch_card(user: dict, cfg: dict, t: Theme, today: date) -> str:
    """fortune + fastfetch: colored ASCII logo on the left, key/value info on the right."""
    parts = [prompt(t, 24, 58, cfg.get("fortune_command", "fortune -s philosophy"))]
    y = 84
    for line in cfg.get("fortune", []):
        parts.append(f'<text class="q" x="{24 + _indent(line, 13)}" y="{y}">{escape(line.lstrip()).replace(" ", "&#160;")}</text>')
        y += 20
    y += 18
    parts.append(prompt(t, 24, y, cfg.get("command", "fastfetch --profile")))
    top = y + 34

    ascii_rows = cfg.get("ascii", [])
    for i, row in enumerate(ascii_rows):
        color = mix(t.blue, t.magenta, i / max(len(ascii_rows) - 1, 1))
        art = escape(row.lstrip()).replace(" ", "&#160;")  # keep the logo's inner spacing
        parts.append(f'<text class="a" x="{24 + _indent(row, 12)}" y="{top + i * 16}" fill="{color}">{art}</text>')

    values = {
        "uptime": uptime(user["createdAt"], today),
        "repos": user["repositories"]["totalCount"],
        "followers": user["followers"]["totalCount"],
        "login": user["login"],
    }
    ix, vx, limit = 430, 548, 54
    host_user, host = PROMPT_HOST.split("@", 1)
    parts.append(
        f'<text class="i" x="{ix}" y="{top}"><tspan fill="{t.green}" font-weight="700">{escape(host_user)}</tspan>'
        f'<tspan fill="{t.fg}">@</tspan><tspan fill="{t.blue}" font-weight="700">{escape(host)}</tspan></text>'
        f'<text class="i" x="{ix}" y="{top + 18}" fill="{t.comment}">{"-" * len(PROMPT_HOST)}</text>'
    )
    iy, summary = top + 40, []
    for n, (key, value) in enumerate(cfg.get("fields", [])):
        for name, real in values.items():
            value = value.replace("{" + name + "}", str(real))
        summary.append(f"{key}: {value}")
        rows = wrap_list(value, limit)
        lines = [f'<text class="k" x="{ix}" y="{iy}">{escape(key)}</text>']
        for j, row in enumerate(rows):
            lines.append(f'<text class="v" x="{vx}" y="{iy + j * 18}">{escape(row)}</text>')
        parts.append(f'<g class="row" style="animation-delay:{n * 70}ms">{"".join(lines)}</g>')
        iy += len(rows) * 18 + 4
    iy += 6
    swatches = (t.red, t.green, t.yellow, t.blue, t.magenta, t.cyan, t.orange, t.fg)
    parts.append("".join(f'<rect x="{ix + i * 26}" y="{iy}" width="24" height="14" fill="{c}"/>' for i, c in enumerate(swatches)))
    height = max(top + len(ascii_rows) * 16, iy + 14) + 24
    css = (
        f".q {{ font-size: 13px; font-style: italic; fill: {t.fg_dim}; }}\n.a {{ font-size: 12px; font-weight: 700; }}\n"
        f".i {{ font-size: 13px; }}\n.k {{ font-size: 13px; font-weight: 700; fill: {t.blue}; }}\n"
        f".v {{ font-size: 13px; fill: {t.fg}; }}\n.row {{ animation: fade .45s ease-out both; }}"
    )
    desc = " ".join(cfg.get("fortune", [])) + " " + "; ".join(summary)
    return window(t, 1000, height, f"{PROMPT_HOST}: ~", f"About {user.get('name') or user['login']}", "\n".join(parts), css, desc)


def detect_card(user: dict, detections: list, t: Theme) -> str:
    """The avatar run through a (pretend) YOLOv8 detector: boxes from scripts/detections.json."""
    size, ax, ay = 220, 24, 82
    accents = (t.blue, t.magenta, t.green, t.orange, t.cyan, t.yellow)
    colors: dict[str, str] = {}
    parts = [
        prompt(t, 24, 58, "yolo detect predict model=yolov8n.pt source=avatar.png"),
        f'<clipPath id="pic"><rect x="{ax}" y="{ay}" width="{size}" height="{size}" rx="8"/></clipPath>',
        f'<image href="{user["avatarData"]}" x="{ax}" y="{ay}" width="{size}" height="{size}" clip-path="url(#pic)"/>',
        f'<g clip-path="url(#pic)"><rect class="scan" x="{ax}" y="{ay}" width="{size}" height="2" fill="{t.cyan}" opacity=".7"/></g>',
    ]
    table = []
    for i, det in enumerate(detections):
        color = colors.setdefault(det["label"], accents[len(colors) % len(accents)])
        x, y, w, h = det["box"]
        bx, by, bw, bh = ax + x * size, ay + y * size, w * size, h * size
        tag = f"{det['label']} {det['conf']:.2f}"
        tw = len(tag) * 6.6 + 8
        ty = by - 15 if by - 15 >= ay else by  # tag sits above the box, or inside at the top edge
        parts.append(
            f'<g class="det" style="animation-delay:{300 + i * 350}ms">'
            f'<rect class="draw" style="animation-delay:{300 + i * 350}ms" x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
            f'fill="none" stroke="{color}" stroke-width="2" pathLength="1"/>'
            f'<rect x="{bx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="15" fill="{color}"/>'
            f'<text class="tag" x="{bx + 4:.1f}" y="{ty + 11:.1f}" fill="{t.bg}">{escape(tag)}</text></g>'
        )
        table.append((det["label"], det["conf"], color, (x, y, w, h)))

    lx, ly = 272, 100
    log = [
        ("Ultralytics YOLOv8n summary (fused): 168 layers, 3,151,904 parameters", t.comment),
        (f"image 1/1 avatar.png: 640x640 {detection_summary(detections)}, 8.3ms", t.fg),
        ("Speed: 1.2ms preprocess, 8.3ms inference, 0.9ms postprocess per image", t.fg_dim),
    ]
    rows = [f'<text class="lg" x="{lx}" y="{ly + i * 22}" fill="{c}">{escape(text)}</text>' for i, (text, c) in enumerate(log)]
    ty = ly + len(log) * 22 + 14
    header = "class        conf   x      y      w      h".replace(" ", "&#160;")
    rows.append(f'<text class="lg" x="{lx}" y="{ty}" fill="{t.comment}">{header}</text>')
    for j, (label, conf, color, (x, y, w, h)) in enumerate(table):
        cells = f"{label:<12} {conf:.2f}   {x:.2f}   {y:.2f}   {w:.2f}   {h:.2f}"
        rows.append(
            f'<circle cx="{lx - 10}" cy="{ty + (j + 1) * 20 - 4}" r="4" fill="{color}"/>'
            f'<text class="lg" x="{lx}" y="{ty + (j + 1) * 20}" fill="{t.fg}">{escape(cells).replace(" ", "&#160;")}</text>'
        )
    end_y = ty + (len(table) + 1) * 20 + 10
    rows.append(
        f'<text class="lg" x="{lx}" y="{end_y}" fill="{t.fg_dim}">Results saved to '
        f'<tspan fill="{t.blue}" font-weight="700">runs/detect/predict</tspan></text>'
    )
    delay = 300 + len(detections) * 350
    parts.extend(f'<g class="ln" style="animation-delay:{delay + k * 120}ms">{row}</g>' for k, row in enumerate(rows))
    height = max(ay + size, end_y) + 22
    css = (
        ".tag { font-size: 11px; font-weight: 700; }\n.lg { font-size: 12px; }\n"
        ".det, .ln { animation: fade .4s ease-out both; }\n"
        ".draw { stroke-dasharray: 1; animation: draw .7s ease-out both; }\n@keyframes draw { from { stroke-dashoffset: 1; } }\n"
        f".scan {{ animation: scan 3.2s linear infinite; }}\n@keyframes scan {{ to {{ transform: translateY({size - 2}px); }} }}"
    )
    desc = f"Avatar with object detection boxes: {detection_summary(detections)}."
    return window(t, 1000, height, f"{PROMPT_HOST}: ~/runs/detect", "YOLO detections on the profile avatar", "\n".join(parts), css, desc)


def clock_card(user: dict, t: Theme) -> str:
    """Punchcard of the user's own commits: weekday rows x hour columns, dot size = commit count."""
    commits = user.get("commits") or []
    grid = commit_punchcard(commits)
    peak = max(max(row) for row in grid)
    x0, y0, sx, sy = 80, 96, 37, 24
    parts = [prompt(t, 24, 58, "git log --date=format:'%a %H' | punchcard")]
    for d, row in enumerate(grid):
        cells = []
        for h, n in enumerate(row):
            cx, cy = x0 + h * sx + sx / 2, y0 + d * sy
            if n:
                f = n / peak
                color = t.levels[min(4, 1 + int(f * 4))]
                cells.append(
                    f'<circle cx="{cx:.1f}" cy="{cy}" r="{3 + 6.5 * f ** 0.5:.1f}" fill="{color}">'
                    f"<title>{WEEKDAYS[d]} {h:02d}:00: {n} commits</title></circle>"
                )
            else:
                cells.append(f'<circle cx="{cx:.1f}" cy="{cy}" r="1.5" fill="{t.line}"/>')
        parts.append(
            f'<text class="m" x="24" y="{y0 + d * sy + 4}">{WEEKDAYS[d]}</text>'
            f'<g class="wk" style="animation-delay:{d * 80}ms">{"".join(cells)}</g>'
        )
    axis_y = y0 + 7 * sy - 2
    parts.append("".join(f'<text class="m" x="{x0 + h * sx + sx / 2:.1f}" y="{axis_y}" text-anchor="middle">{h:02d}</text>' for h in range(0, 24, 3)))
    kind = chronotype(grid)
    if kind:
        label, pct, start, end = kind
        pd, ph = max(((d, h) for d in range(7) for h in range(24)), key=lambda dh: grid[dh[0]][dh[1]])
        summary = (
            f"# {label} · {pct}% of commits between {start:02d}:00-{end:02d}:00 · peak {WEEKDAYS[pd]} {ph:02d}:00 · "
            f"{len(commits)} commits in the last year (UTC+7)"
        )
    else:
        summary = "# no commits in the last year"
    parts.append(f'<text class="s" x="24" y="{axis_y + 30}">{escape(summary)}</text>')
    css = (
        f".m {{ font-size: 11px; fill: {t.comment}; }}\n.s {{ font-size: 13px; fill: {t.fg_dim}; }}\n"
        ".wk { animation: fade .5s ease-out both; }"
    )
    return window(
        t, 1000, axis_y + 52, f"{PROMPT_HOST}: ~/commit-clock", f"Commit clock for {user['login']}", "\n".join(parts), css,
        summary.lstrip("# "),
    )


def commits_card(user: dict, t: Theme) -> str:
    """`git log --oneline` across public repos: sha, repo, conventional type and message."""
    commits = recent_commits(user.get("commits") or [], user["login"])
    palette = {"feat": t.green, "fix": t.red, "docs": t.blue, "refactor": t.magenta, "perf": t.orange, "test": t.yellow, "style": t.cyan}
    rows = []
    for i, c in enumerate(commits):
        y = 92 + i * 24
        msg = _short(c["msg"], max(24, 96 - len(c["repo"])))
        kind = commit_type(msg)
        if kind:
            prefix, rest = msg.split(":", 1)
            message = (
                f'<tspan dx="8" fill="{palette.get(kind, t.comment)}">{escape(prefix)}:</tspan>'
                f'<tspan dx="8" fill="{t.fg}">{escape(rest.strip())}</tspan>'
            )
        else:
            message = f'<tspan dx="8" fill="{t.fg}">{escape(msg)}</tspan>'
        when = c["at"].astimezone(TIMEZONE).strftime("%b %d %H:%M")
        rows.append(
            f'<g class="row" style="animation-delay:{i * 90}ms"><text class="r" x="24" y="{y}">'
            f'<tspan fill="{t.yellow}">{escape(c["sha"])}</tspan><tspan dx="8" fill="{t.cyan}">({escape(c["repo"])})</tspan>'
            f'{message}</text><text class="dt" x="976" y="{y}" text-anchor="end">{when}</text></g>'
        )
    if not rows:
        rows.append(f'<text class="dt" x="24" y="92">no commits in public repositories this year</text>')
    height = 92 + max(len(commits), 1) * 24 + 2
    css = f".r {{ font-size: 13px; }}\n.dt {{ font-size: 12px; fill: {t.comment}; }}\n.row {{ animation: fade .45s ease-out both; }}"
    desc = "; ".join(f"{c['repo']}: {c['msg']}" for c in commits) or "No commits in public repositories this year."
    return window(
        t, 1000, height, f"{PROMPT_HOST}: ~/git", f"Latest commits by {user['login']}",
        "\n".join([prompt(t, 24, 58, f"git log --all --oneline -n {len(commits) or 6}"), *rows]), css, desc,
    )


def render_all(user: dict, config: dict, t: Theme, today: date) -> dict[str, str]:
    """All cards for one theme. config: {"toolbox": {...}, "fastfetch": {...}|None, "detections": [...]|None}."""
    cards = {
        "profile": profile_card(user, t),
        "stats": stats_card(user, t, today),
        "streak": streak_card(user, t, today),
        "heatmap": heatmap_card(user, t),
        "languages": languages_card(user, t),
        "projects": projects_card(user, t),
        "toolbox": toolbox_card(config["toolbox"], t),
    }
    # A card whose data could not be fetched is skipped, so the last good copy stays in the repo.
    if user.get("events") is not None:
        cards["activity"] = activity_card(user, t)
    if user.get("commits") is not None:
        cards["clock"] = clock_card(user, t)
        cards["commits"] = commits_card(user, t)
    if config.get("fastfetch"):
        cards["fastfetch"] = fastfetch_card(user, config["fastfetch"], t, today)
    if config.get("detections") and user.get("avatarData"):
        cards["detect"] = detect_card(user, config["detections"], t)
    return {f"{name}{t.suffix}.svg": svg for name, svg in cards.items()}


def load_config(directory: Path) -> dict:
    return {
        "toolbox": load_toolbox(directory / "toolbox.json"),
        "fastfetch": load_json(directory / "fastfetch.json"),
        "detections": load_json(directory / "detections.json"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "suriyen-creator"))
    parser.add_argument("--out", default="assets/cards", type=Path)
    parser.add_argument("--config", default=Path(__file__).parent, type=Path,
                        help="directory with toolbox.json, fastfetch.json and detections.json")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        sys.exit("Set GITHUB_TOKEN or GH_TOKEN (e.g. GH_TOKEN=\"$(gh auth token)\")")

    config = load_config(args.config)
    user = fetch(args.user, token)
    today = datetime.now(timezone.utc).date()
    args.out.mkdir(parents=True, exist_ok=True)
    for t in THEMES:
        for name, svg in render_all(user, config, t, today).items():
            (args.out / name).write_text(svg, encoding="utf-8")
            print(f"wrote {args.out / name}")


if __name__ == "__main__":
    main()
