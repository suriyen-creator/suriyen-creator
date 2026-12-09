#!/usr/bin/env python3
"""Render TokyoNight terminal-style GitHub profile cards as static SVGs.

Every card is written twice: NAME.svg (TokyoNight Night) and NAME-light.svg
(TokyoNight Day), so the README can switch on the viewer's color scheme.

  heatmap    contribution calendar for the last year, streaks and key totals
  languages  language share across public, non-fork repositories
  projects   pinned repositories (or the most recently pushed ones)
  fastfetch  fortune + fastfetch-style intro from scripts/fastfetch.json
  detect     YOLO-style detection boxes over the avatar (scripts/detections.json)
  clock      commit punchcard: weekday x hour of the user's own commits

Standard library only. Needs a token in GITHUB_TOKEN or GH_TOKEN;
the Actions-provided token is enough for public data.

  GH_TOKEN="$(gh auth token)" python3 scripts/generate_cards.py --user suriyen-creator
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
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


def _indent(text: str, font_size: int) -> float:
    """Leading spaces as an x offset: renderers may drop leading (even non-breaking) spaces."""
    return round((len(text) - len(text.lstrip(" "))) * font_size * 0.6, 1)


def now_training(commits: list, login: str, today: date) -> dict | None:
    """Repo of the newest commit (profile repo excluded) and which of the last 7 local days it got commits."""
    own = [c for c in commits if c["repo"] != login]
    if not own:
        return None
    repo = own[0]["repo"]
    active = {c["at"].astimezone(TIMEZONE).date() for c in own if c["repo"] == repo}
    days = [today - timedelta(days=6 - d) in active for d in range(7)]
    return {"repo": repo, "days": days, "last": own[0]["at"]}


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


def arm_ik(dx: float, dy: float, l1: float, l2: float) -> tuple[float, float]:
    """Two-link planar inverse kinematics in screen coordinates (y down): (shoulder, elbow) in degrees."""
    c = (dx * dx + dy * dy - l1 * l1 - l2 * l2) / (2 * l1 * l2)
    elbow = math.acos(max(-1.0, min(1.0, c)))
    shoulder = math.atan2(dy, dx) - math.atan2(l2 * math.sin(elbow), l1 + l2 * math.cos(elbow))
    return math.degrees(shoulder), math.degrees(elbow)


def arm_fk(shoulder: float, elbow: float, l1: float, l2: float) -> tuple[float, float]:
    """End-effector offset from the base for joint angles in degrees."""
    a, b = math.radians(shoulder), math.radians(shoulder + elbow)
    return l1 * math.cos(a) + l2 * math.cos(b), l1 * math.sin(a) + l2 * math.sin(b)


def mix(a: str, b: str, f: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(round(x + (y - x) * f) for x, y in zip(_rgb(a), _rgb(b))))


# ---------------------------------------------------------------- drawing


def window(
    t: Theme, width: int, height: int, title: str, label: str, body: str, css: str = "", desc: str = "",
    chrome: str = "terminal",
) -> str:
    """Card frame around a body: chrome is "terminal" (title bar), "hud" (camera viewfinder) or "blueprint".

    `label` becomes the SVG <title>, `desc` a plain-text summary of the data for screen readers.
    """
    desc = " ".join((desc or label).split())
    frame = {"terminal": _terminal_chrome, "hud": _hud_chrome, "blueprint": _blueprint_chrome}[chrome]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="card-title card-desc">
<title id="card-title">{escape(label)}</title>
<desc id="card-desc">{escape(desc)}</desc>
<style>
text {{ font-family: {FONT}; }}
.tb {{ font-size: 12px; fill: {t.comment}; }}
.hd {{ font-size: 11px; font-weight: 700; letter-spacing: 2px; }}
.p {{ font-size: 13px; fill: {t.fg}; }}
.cur {{ animation: blink 1.1s steps(1) infinite; }}
@keyframes blink {{ 50% {{ opacity: 0; }} }}
@keyframes fade {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
{css}
@media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
</style>
{frame(t, width, height, title)}
{body}
</svg>
"""


def _terminal_chrome(t: Theme, width: int, height: int, title: str) -> str:
    return f"""<clipPath id="win"><rect width="{width}" height="{height}" rx="10"/></clipPath>
<g clip-path="url(#win)">
<rect width="{width}" height="{height}" fill="{t.bg}"/>
<rect width="{width}" height="30" fill="{t.bg_dark}"/>
<rect y="30" width="{width}" height="1" fill="{t.line}"/>
</g>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="9.5" fill="none" stroke="{t.line}"/>
<circle cx="18" cy="15" r="5" fill="{t.red}"/>
<circle cx="35" cy="15" r="5" fill="{t.yellow}"/>
<circle cx="52" cy="15" r="5" fill="{t.green}"/>
<text class="tb" x="{width / 2:g}" y="19" text-anchor="middle">{escape(title)}</text>"""


def _hud_chrome(t: Theme, width: int, height: int, title: str) -> str:
    """Camera viewfinder: corner brackets, uppercase title, blinking REC dot."""
    m, arm = 10, 22
    corners = "".join(
        f'<path d="M{x} {y + dy * arm} V{y} H{x + dx * arm}" fill="none" stroke="{t.cyan}" stroke-width="2"/>'
        for x, y, dx, dy in ((m, m, 1, 1), (width - m, m, -1, 1), (m, height - m, 1, -1), (width - m, height - m, -1, -1))
    )
    return f"""<rect width="{width}" height="{height}" rx="10" fill="{t.bg}"/>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="9.5" fill="none" stroke="{t.line}"/>
{corners}
<text class="hd" x="28" y="32" fill="{t.cyan}">{escape(title.upper())}</text>
<circle class="cur" cx="{width - 78}" cy="28" r="5" fill="{t.red}"/>
<text class="hd" x="{width - 66}" y="32" fill="{t.red}">REC</text>"""


def _blueprint_chrome(t: Theme, width: int, height: int, title: str) -> str:
    """Engineering drawing: faint grid, border and a title tag."""
    return f"""<pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse">
<path d="M20 0 H0 V20" fill="none" stroke="{t.line}" stroke-width="1" opacity=".55"/></pattern>
<rect width="{width}" height="{height}" rx="10" fill="{t.bg}"/>
<rect x="8" y="8" width="{width - 16}" height="{height - 16}" rx="4" fill="url(#grid)"/>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="9.5" fill="none" stroke="{t.line}"/>
<rect x="8.5" y="8.5" width="{width - 17}" height="{height - 17}" rx="4" fill="none" stroke="{t.blue}" stroke-opacity=".45"/>
<text class="hd" x="28" y="32" fill="{t.blue}">{escape(title.upper())}</text>"""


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


# ---------------------------------------------------------------- cards


def heatmap_card(user: dict, t: Theme, today: date) -> str:
    """Contribution calendar on a robot cell: a top-down Dobot arm picks the busiest recent days into a bin.

    Streaks and key totals sit underneath. Without animation the arm rests over the bin and every cell is in place.
    """
    calendar = user["contributionsCollection"]["contributionCalendar"]
    weeks = calendar["weeks"]
    width, cell, step, x0, y0 = 1000, 12, 15, 64, 76
    groups, months, cells = [], [], []
    last_month, last_label_week = None, -10
    for w, week in enumerate(weeks):
        days = week["contributionDays"]
        month = days[0]["date"][:7]
        if month != last_month and w - last_label_week >= 3:
            label = datetime.strptime(month, "%Y-%m").strftime("%b")
            months.append(f'<text class="m" x="{x0 + w * step}" y="{y0 - 10}">{label}</text>')
            last_label_week = w
        last_month = month
        for day in days:
            cells.append((x0 + w * step, y0 + day["weekday"] * step, day))
    # --- the arm: base right of the grid, bin above it.
    base, l1, l2 = (918.0, 196.0), 104.0, 100.0
    bin_c = (952.0, 98.0)
    slots = [(bin_c[0] + sx, bin_c[1] + sy) for sy in (-7, 7) for sx in (-9, 9)]
    reach = [
        (x, y, day) for x, y, day in cells
        if day["contributionCount"] and abs(l1 - l2) + 20 <= math.dist(base, (x + cell / 2, y + cell / 2)) <= l1 + l2 - 6
    ]
    picks = sorted(reach, key=lambda c: (c[2]["contributionCount"], c[2]["date"]), reverse=True)[: len(slots)]
    picked = {day["date"]: k for k, (_, _, day) in enumerate(picks)}

    rects = []
    for x, y, day in cells:
        k = picked.get(day["date"])
        cls = f' class="src{k}"' if k is not None else ""
        rects.append(
            f'<rect{cls} x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2.5" fill="{t.level(day["contributionLevel"])}">'
            f'<title>{day["date"]}: {day["contributionCount"]}</title></rect>'
        )
    groups.append(f'<g class="wk">{"".join(rects)}</g>')

    def pose(point: tuple[float, float]) -> tuple[float, float]:
        return arm_ik(point[0] - base[0], point[1] - base[1], l1, l2)

    travel, dwell = 1.3, 0.35
    rest = pose(bin_c)
    # Timeline of (time, joint pose): bin -> cell -> slot in the bin, per pick.
    keys, events, clock = [(0.0, rest)], [], 0.5
    keys.append((clock, rest))
    for k, (x, y, day) in enumerate(picks):
        target = pose((x + cell / 2, y + cell / 2))
        clock += travel
        keys.append((clock, target))
        grab = clock
        clock += dwell
        keys.append((clock, target))
        clock += travel
        keys.append((clock, pose(slots[k])))
        events.append((grab, clock - travel, clock))
        clock += dwell
        keys.append((clock, pose(slots[k])))
    clock += travel
    keys.append((clock, rest))
    period = clock + 1.5
    keys.append((period, rest))

    def joints_at(time: float) -> tuple[float, float]:
        for (ta, pa), (tb, pb) in zip(keys, keys[1:]):
            if ta <= time <= tb:
                f = 0 if tb == ta else (time - ta) / (tb - ta)
                f = f * f * (3 - 2 * f)  # smoothstep: ease in and out of every move
                return pa[0] + (pb[0] - pa[0]) * f, pa[1] + (pb[1] - pa[1]) * f
        return rest

    samples = [round(n * 0.1, 2) for n in range(int(period / 0.1) + 1)]
    pct = lambda time: f"{100 * time / period:.2f}%"  # noqa: E731
    l1_frames = "".join(f"{pct(tm)}{{transform:rotate({joints_at(tm)[0]:.1f}deg)}}" for tm in samples)
    l2_frames = "".join(f"{pct(tm)}{{transform:rotate({joints_at(tm)[1]:.1f}deg)}}" for tm in samples)
    anim_css = [
        f".j1 {{ transform-box: view-box; transform-origin: {base[0]}px {base[1]}px; transform: rotate({rest[0]:.1f}deg); animation: j1 {period:.1f}s linear infinite; }}",
        f".j2 {{ transform-box: view-box; transform-origin: {base[0] + l1}px {base[1]}px; transform: rotate({rest[1]:.1f}deg); animation: j2 {period:.1f}s linear infinite; }}",
        f"@keyframes j1 {{ {l1_frames} }}",
        f"@keyframes j2 {{ {l2_frames} }}",
    ]
    carried = []
    for k, (grab, lift, drop) in enumerate(events):
        x, y, day = picks[k]
        frames = [f"0%,{pct(grab - 0.05)}{{opacity:0;transform:translate({x + cell / 2:.1f}px,{y + cell / 2:.1f}px)}}"]
        for tm in [grab + n * 0.1 for n in range(int((drop - grab) / 0.1) + 1)] + [drop]:
            ex, ey = arm_fk(*joints_at(tm), l1, l2)
            frames.append(f"{pct(tm)}{{opacity:1;transform:translate({base[0] + ex:.1f}px,{base[1] + ey:.1f}px)}}")
        frames.append(f"{pct(period - 0.4)}{{opacity:1;transform:translate({slots[k][0]:.1f}px,{slots[k][1]:.1f}px)}}")
        frames.append(f"{pct(period - 0.1)},100%{{opacity:0;transform:translate({slots[k][0]:.1f}px,{slots[k][1]:.1f}px)}}")
        anim_css.append(f".c{k} {{ opacity: 0; animation: c{k} {period:.1f}s linear infinite; }}")
        anim_css.append(f"@keyframes c{k} {{ {''.join(frames)} }}")
        anim_css.append(
            f".src{k} {{ animation: s{k} {period:.1f}s linear infinite; }}"
            f"@keyframes s{k} {{ 0%,{pct(grab - 0.05)}{{opacity:1}} {pct(grab)},{pct(period - 0.2)}{{opacity:.12}} 100%{{opacity:1}} }}"
        )
        carried.append(
            f'<g class="c{k}"><rect x="{-cell / 2}" y="{-cell / 2}" width="{cell}" height="{cell}" rx="2.5" '
            f'fill="{t.level(day["contributionLevel"])}" stroke="{t.fg}" stroke-width="1"/></g>'
        )

    bx, by = base
    tray = (
        f'<rect x="{bin_c[0] - 24}" y="{bin_c[1] - 18}" width="48" height="36" rx="4" fill="{t.bg_dark}" stroke="{t.comment}" stroke-dasharray="3 3"/>'
        f'<text class="m" x="{bin_c[0]}" y="{bin_c[1] - 24}" text-anchor="middle">BIN</text>'
    )
    gripper = (
        f'<path d="M{bx + l1 + l2 - 4} {by - 7} h10 v14 h-10" fill="none" stroke="{t.cyan}" stroke-width="3" stroke-linejoin="round"/>'
    )
    arm = (
        f'<circle cx="{bx}" cy="{by}" r="22" fill="{t.bg_dark}" stroke="{t.blue}" stroke-width="2"/>'
        f'<g class="j1"><line x1="{bx}" y1="{by}" x2="{bx + l1}" y2="{by}" stroke="{t.comment}" stroke-width="14" stroke-linecap="round"/>'
        f'<g class="j2"><line x1="{bx + l1}" y1="{by}" x2="{bx + l1 + l2 - 4}" y2="{by}" stroke="{t.blue}" stroke-width="9" stroke-linecap="round"/>'
        f'{gripper}<circle cx="{bx + l1}" cy="{by}" r="7" fill="{t.bg_dark}" stroke="{t.blue}" stroke-width="2"/></g>'
        f'<circle cx="{bx}" cy="{by}" r="8" fill="{t.blue}"/></g>'
        f'<text class="m" x="{bx}" y="{by + 38}" text-anchor="middle">J1 · J2</text>'
    )

    weekdays = "".join(
        f'<text class="m" x="24" y="{y0 + d * step + 10}">{name}</text>' for d, name in ((1, "Mon"), (3, "Wed"), (5, "Fri"))
    )
    footer_y = y0 + 7 * step + 62
    all_days = [d for wk in weeks for d in wk["contributionDays"]]
    best = max(all_days, key=lambda d: d["contributionCount"], default=None)
    summary = f"{calendar['totalContributions']} contributions in the last year"
    if best and best["contributionCount"]:
        summary += f"  ·  busiest day {_fmt(date.fromisoformat(best['date']))} ({best['contributionCount']})"
    # Totals row (formerly the separate stats and streak cards).
    streaks = compute_streaks(user["allDays"], today)
    stats = [
        (streaks["total"], "all-time contribs", t.blue),
        (streaks["current"], "current streak", t.magenta),
        (streaks["longest"], "longest streak", t.cyan),
        (user["contributionsCollection"]["totalCommitContributions"], "commits (1y)", t.green),
        (user["pullRequests"]["totalCount"], "pull requests", t.yellow),
        (sum(r["stargazerCount"] for r in user["repositories"]["nodes"]), "stars", t.orange),
    ]
    rule_y, row_y = footer_y + 20, footer_y + 54
    col = (width - 48) / len(stats)
    figures = [f'<rect x="24" y="{rule_y}" width="{width - 48}" height="1" fill="{t.line}"/>']
    for i, (value, label, color) in enumerate(stats):
        cx = 24 + col * (i + 0.5)
        figures.append(
            f'<g class="fig" style="animation-delay:{600 + i * 90}ms">'
            f'<text class="fv" x="{cx:.1f}" y="{row_y}" text-anchor="middle" fill="{color}">{value}</text>'
            f'<text class="fl" x="{cx:.1f}" y="{row_y + 18}" text-anchor="middle">{label}</text></g>'
        )
    legend_x = 24 + round(len(summary) * 12 * 0.6) + 64  # right after the summary, clear of the arm
    legend = (
        f'<text class="m" x="{legend_x - 8}" y="{footer_y}" text-anchor="end">less</text>'
        + "".join(
            f'<rect x="{legend_x + i * step}" y="{footer_y - 10}" width="{cell}" height="{cell}" rx="2.5" fill="{c}"/>'
            for i, c in enumerate(t.levels)
        )
        + f'<text class="m" x="{legend_x + 5 * step + 4}" y="{footer_y}">more</text>'
    )
    body = "\n".join(
        [
            *months, weekdays, *groups, tray, *carried, arm,
            f'<text class="s" x="24" y="{footer_y}">{escape(summary)}</text>',
            legend,
            *figures,
        ]
    )
    css = (
        f".m {{ font-size: 11px; fill: {t.comment}; }}\n.s {{ font-size: 12px; fill: {t.fg_dim}; }}\n"
        ".wk, .fig { animation: fade .5s ease-out both; }\n"
        ".fv { font-size: 22px; font-weight: 800; }\n"
        f".fl {{ font-size: 11px; fill: {t.comment}; }}\n" + "\n".join(anim_css)
    )
    picked_txt = ", ".join(f"{day['date']} ({day['contributionCount']})" for _, _, day in picks)
    desc = (
        summary.replace("  ·  ", ", ") + ". " + ", ".join(f"{label}: {value}" for value, label, _ in stats) + "."
        + (f" A robot arm animation picks the busiest recent days: {picked_txt}." if picks else "")
    )
    return window(
        t, width, row_y + 40, "cell-01 · contribution sorter", f"Contributions of {user['login']}", body, css, desc,
        chrome="blueprint",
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
    left_bottom = top + len(ascii_rows) * 16
    status = now_training(user.get("commits") or [], user["login"], today)
    if status:
        sy = left_bottom + 22
        week = "".join(
            f'<rect class="ep" style="animation-delay:{400 + d * 120}ms" x="{24 + d * 18}" y="{sy + 34}" width="14" height="14" rx="3" '
            f'fill="{t.green if active else t.line}"/>'
            for d, active in enumerate(status["days"])
        )
        parts.append(
            f'<text class="hd" x="24" y="{sy}" fill="{t.comment}"><tspan class="cur" fill="{t.green}">▶</tspan> NOW TRAINING</text>'
            f'<text class="nt" x="24" y="{sy + 24}">{escape(status["repo"])}</text>{week}'
            f'<text class="i" x="{24 + 7 * 18 + 8}" y="{sy + 46}" fill="{t.fg_dim}">epoch {sum(status["days"])}/7</text>'
            f'<text class="m2" x="24" y="{sy + 70}">last commit {status["last"].astimezone(TIMEZONE).strftime("%b %d %H:%M")} (UTC+7)</text>'
        )
        summary.append(f"Now training: {status['repo']}, active {sum(status['days'])} of the last 7 days")
        left_bottom = sy + 70
    height = max(left_bottom, iy + 14) + 24
    css = (
        f".q {{ font-size: 13px; font-style: italic; fill: {t.fg_dim}; }}\n.a {{ font-size: 12px; font-weight: 700; }}\n"
        f".i {{ font-size: 13px; }}\n.k {{ font-size: 13px; font-weight: 700; fill: {t.blue}; }}\n"
        f".v {{ font-size: 13px; fill: {t.fg}; }}\n.row {{ animation: fade .45s ease-out both; }}\n"
        f".nt {{ font-size: 16px; font-weight: 800; fill: {t.blue}; }}\n.m2 {{ font-size: 11px; fill: {t.comment}; }}\n"
        ".ep { animation: fade .3s ease-out both; }"
    )
    desc = " ".join(cfg.get("fortune", [])) + " " + "; ".join(summary)
    return window(t, 1000, height, f"{PROMPT_HOST}: ~", f"About {user.get('name') or user['login']}", "\n".join(parts), css, desc)


def detect_card(user: dict, detections: list, t: Theme) -> str:
    """The avatar run through a (pretend) YOLOv8 detector: boxes from scripts/detections.json."""
    size, ax, ay = 220, 40, 52
    accents = (t.blue, t.magenta, t.green, t.orange, t.cyan, t.yellow)
    colors: dict[str, str] = {}
    parts = [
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

    lx, ly = 300, 70
    log = [
        ("$ yolo detect predict model=yolov8n.pt source=avatar.png", t.green),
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
    height = max(ay + size, end_y) + 34
    css = (
        ".tag { font-size: 11px; font-weight: 700; }\n.lg { font-size: 12px; }\n"
        ".det, .ln { animation: fade .4s ease-out both; }\n"
        ".draw { stroke-dasharray: 1; animation: draw .7s ease-out both; }\n@keyframes draw { from { stroke-dashoffset: 1; } }\n"
        f".scan {{ animation: scan 3.2s linear infinite; }}\n@keyframes scan {{ to {{ transform: translateY({size - 2}px); }} }}"
    )
    desc = f"Avatar with object detection boxes: {detection_summary(detections)}."
    return window(
        t, 1000, height, "yolov8n · detect · avatar.png", "YOLO detections on the profile avatar", "\n".join(parts), css, desc,
        chrome="hud",
    )


def clock_card(user: dict, t: Theme) -> str:
    """Commit radar: hour of day around the dial, weekday as ring (Sun inside), a sweep lights each blip."""
    commits = user.get("commits") or []
    grid = commit_punchcard(commits)
    peak = max(max(row) for row in grid)
    width, height, cx, cy, r_in, r_out, period = 1000, 370, 196, 206, 34, 118, 6
    ring = (r_out - r_in) / 6

    def at(radius: float, hour: float) -> tuple[float, float]:
        angle = math.radians(hour * 15 - 90)  # 00:00 at the top, clockwise
        return cx + radius * math.cos(angle), cy + radius * math.sin(angle)

    parts = [f'<circle cx="{cx}" cy="{cy}" r="{r_out + 12}" fill="{t.bg_dark}" stroke="{t.line}"/>']
    for d in range(7):
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r_in + d * ring:.1f}" fill="none" stroke="{t.line}" stroke-dasharray="2 4"/>')
    for h in range(0, 24, 3):
        x1, y1 = at(r_in - 6, h)
        x2, y2 = at(r_out + 12, h)
        lx, ly = at(r_out + 26, h)
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{t.line}"/>'
            f'<text class="m" x="{lx:.1f}" y="{ly + 4:.1f}" text-anchor="middle">{h:02d}</text>'
        )
    # Sweep: a fading wedge plus a bright leading edge, rotating once per `period` seconds.
    wedge = []
    for k in range(12):
        a0, a1 = -90 - (k + 1) * 3, -90 - k * 3
        p0 = (cx + r_out * math.cos(math.radians(a0)), cy + r_out * math.sin(math.radians(a0)))
        p1 = (cx + r_out * math.cos(math.radians(a1)), cy + r_out * math.sin(math.radians(a1)))
        wedge.append(
            f'<path d="M{cx} {cy} L{p0[0]:.1f} {p0[1]:.1f} A{r_out} {r_out} 0 0 1 {p1[0]:.1f} {p1[1]:.1f} Z" '
            f'fill="{t.green}" opacity="{0.22 * (1 - k / 12):.3f}"/>'
        )
    parts.append(
        f'<g class="sweep">{"".join(wedge)}<line x1="{cx}" y1="{cy}" x2="{cx}" y2="{cy - r_out}" stroke="{t.green}" stroke-width="2"/></g>'
    )
    blips = []
    for d, row in enumerate(grid):
        for h, n in enumerate(row):
            if not n:
                continue
            f = n / peak
            x, y = at(r_in + d * ring, h + 0.5)
            delay = period * (h + 0.5) / 24 - period  # negative: in phase with the sweep from the start
            blips.append(
                f'<circle class="blip" style="animation-delay:{delay:.2f}s" cx="{x:.1f}" cy="{y:.1f}" r="{2.5 + 4.5 * f ** 0.5:.1f}" '
                f'fill="{t.levels[min(4, 1 + int(f * 4))] if f < 0.75 else t.green}">'
                f"<title>{WEEKDAYS[d]} {h:02d}:00: {n} commits</title></circle>"
            )
    parts.extend(blips)
    parts.append(f'<circle cx="{cx}" cy="{cy}" r="3" fill="{t.green}"/>')
    parts.append(f'<text class="m" x="{cx}" y="{cy + r_in - 8:.1f}" text-anchor="middle">Sun</text>')
    parts.append(f'<text class="m" x="{cx}" y="{cy + r_out - 4:.1f}" text-anchor="middle">Sat</text>')

    # Readout panel.
    px = 440
    kind = chronotype(grid)
    if kind:
        label, pct, start, end = kind
        pd, ph = max(((d, h) for d in range(7) for h in range(24)), key=lambda dh: grid[dh[0]][dh[1]])
        rows = [
            ("MODE", label, t.green),
            ("BAND", f"{pct}% of commits {start:02d}:00-{end:02d}:00", t.fg),
            ("PEAK", f"{WEEKDAYS[pd]} {ph:02d}:00", t.yellow),
            ("TRACKS", f"{len(commits)} commits / 365 days", t.fg),
        ]
        summary = f"{label}, {pct}% of commits between {start:02d}:00 and {end:02d}:00, peak {WEEKDAYS[pd]} {ph:02d}:00, {len(commits)} commits in the last year (UTC+7)."
    else:
        rows = [("MODE", "no contacts", t.comment)]
        summary = "No commits in the last year."
    for k, (key, value, color) in enumerate(rows):
        y = 90 + k * 30
        parts.append(
            f'<g class="ln" style="animation-delay:{k * 120}ms"><text class="hd" x="{px}" y="{y}" fill="{t.comment}">{key}</text>'
            f'<text class="rv" x="{px + 100}" y="{y}" fill="{color}">{escape(value)}</text></g>'
        )
    hours = [sum(row[h] for row in grid) for h in range(24)]
    top = max(hours) or 1
    bx, by, bw, bh = px, 322, 22, 90
    parts.append(f'<text class="hd" x="{px}" y="{by - bh - 14}" fill="{t.comment}">COMMITS BY HOUR (UTC+7)</text>')
    for h, n in enumerate(hours):
        hgt = max(2, bh * n / top)
        parts.append(
            f'<rect class="bar" style="animation-delay:{h * 30}ms" x="{bx + h * bw}" y="{by - hgt:.1f}" width="{bw - 4}" height="{hgt:.1f}" rx="2" '
            f'fill="{t.green if n == top and n else t.blue if n else t.line}"><title>{h:02d}:00: {n}</title></rect>'
        )
    parts.append("".join(f'<text class="m" x="{bx + h * bw + (bw - 4) / 2}" y="{by + 16}" text-anchor="middle">{h:02d}</text>' for h in range(0, 24, 3)))
    css = (
        f".m {{ font-size: 11px; fill: {t.comment}; }}\n.rv {{ font-size: 15px; font-weight: 700; }}\n"
        f".sweep {{ transform-box: view-box; transform-origin: {cx}px {cy}px; animation: spin {period}s linear infinite; }}\n"
        "@keyframes spin { to { transform: rotate(360deg); } }\n"
        f".blip {{ animation: ping {period}s linear infinite; }}\n"
        "@keyframes ping { 0% { opacity: 1; } 60% { opacity: .35; } 100% { opacity: .35; } }\n"
        ".ln { animation: fade .45s ease-out both; }\n"
        ".bar { animation: rise .6s ease-out both; transform-box: fill-box; transform-origin: bottom; }\n"
        "@keyframes rise { from { transform: scaleY(0); } }"
    )
    return window(t, width, height, "commit radar · utc+7", f"Commit radar for {user['login']}", "\n".join(parts), css, summary, chrome="hud")


def render_all(user: dict, config: dict, t: Theme, today: date) -> dict[str, str]:
    """All cards for one theme. config: {"fastfetch": {...}|None, "detections": [...]|None}."""
    cards = {
        "heatmap": heatmap_card(user, t, today),
        "languages": languages_card(user, t),
        "projects": projects_card(user, t),
    }
    # A card whose data could not be fetched is skipped, so the last good copy stays in the repo.
    if user.get("commits") is not None:
        cards["clock"] = clock_card(user, t)
    if config.get("fastfetch"):
        cards["fastfetch"] = fastfetch_card(user, config["fastfetch"], t, today)
    if config.get("detections") and user.get("avatarData"):
        cards["detect"] = detect_card(user, config["detections"], t)
    return {f"{name}{t.suffix}.svg": svg for name, svg in cards.items()}


def load_config(directory: Path) -> dict:
    return {
        "fastfetch": load_json(directory / "fastfetch.json"),
        "detections": load_json(directory / "detections.json"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "suriyen-creator"))
    parser.add_argument("--out", default="assets/cards", type=Path)
    parser.add_argument("--config", default=Path(__file__).parent, type=Path,
                        help="directory with fastfetch.json and detections.json")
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
