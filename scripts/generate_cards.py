#!/usr/bin/env python3
"""Render TokyoNight terminal-style GitHub profile cards as static SVGs.

Every card is written twice: NAME.svg (TokyoNight Night) and NAME-light.svg
(TokyoNight Day), so the README can switch on the viewer's color scheme.

  heatmap    contribution calendar for the last year, streaks and key totals
  projects   htop-style list of the busiest repos (90 days), topped up with pinned ones
  hero       avatar with YOLO-style boxes, profile, stack, current work and languages (scripts/hero.json)
  roadmap    what I am learning as a pacman -Syu run (scripts/roadmap.json)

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


CHRONOTYPES = (("early bird", 5, 11), ("day shift", 11, 17), ("evening", 17, 23), ("night owl", 23, 29))


def now_training(commits: list, login: str, today: date) -> dict | None:
    """Repo of the newest commit (profile repo excluded) and which of the last 7 local days it got commits."""
    own = [c for c in commits if c["repo"] != login]
    if not own:
        return None
    repo = own[0]["repo"]
    active = {c["at"].astimezone(TIMEZONE).date() for c in own if c["repo"] == repo}
    days = [today - timedelta(days=6 - d) in active for d in range(7)]
    return {"repo": repo, "days": days, "last": own[0]["at"]}


def busiest_repos(commits: list, login: str, today: date, days: int = 90) -> list[tuple[str, int]]:
    """[(repo, commits in the last `days` local days)], busiest first; the profile repo is left out."""
    since = today - timedelta(days=days - 1)
    counts: dict[str, int] = {}
    for c in commits:
        if c["repo"] != login and c["at"].astimezone(TIMEZONE).date() >= since:
            counts[c["repo"]] = counts.get(c["repo"], 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[1], reverse=True)


def load_average(commits: list, today: date) -> tuple[float, float, float]:
    """Commits per day over the last 1, 7 and 30 local days, like `uptime`'s load average."""
    local = [c["at"].astimezone(TIMEZONE).date() for c in commits]
    return tuple(sum(1 for d in local if d > today - timedelta(days=n)) / n for n in (1, 7, 30))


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


# Dobot Magician geometry in millimetres (URDF of jkaniuka/magician_ros2) and joint limits in degrees (Dobot spec).
# J2 leans the rear arm forward from vertical, J3 pitches the forearm down from horizontal. The parallelogram
# linkage makes both angles absolute and keeps the tool vertical.
REAR_ARM, FOREARM, FLANGE, CUP_DROP = 135.0, 147.0, 60.0, 69.0
SHOULDER_HEIGHT, CRANK, MAX_REACH = 131.0, 46.0, 320.0
J2_LIMITS, J3_LIMITS, FOLD_LIMIT = (-5.0, 90.0), (-15.0, 90.0), 70.0


def magician_fk(j2: float, j3: float) -> tuple[float, float]:
    """Suction cup tip as (reach, height) from the shoulder joint."""
    a, b = math.radians(j2), math.radians(j3)
    return (
        REAR_ARM * math.sin(a) + FOREARM * math.cos(b) + FLANGE,
        REAR_ARM * math.cos(a) - FOREARM * math.sin(b) - CUP_DROP,
    )


def magician_ik(reach: float, height: float) -> tuple[float, float] | None:
    """Joint angles (J2, J3) that put the cup tip at (reach, height), or None if the real arm cannot get there."""
    x, z = reach - FLANGE, height + CUP_DROP
    dist = math.hypot(x, z)
    if reach > MAX_REACH or not abs(REAR_ARM - FOREARM) < dist < REAR_ARM + FOREARM:
        return None
    at_shoulder = math.acos((REAR_ARM**2 + dist**2 - FOREARM**2) / (2 * REAR_ARM * dist))
    j2 = math.degrees(math.atan2(x, z) - at_shoulder)  # elbow up
    ex, ez = REAR_ARM * math.sin(math.radians(j2)), REAR_ARM * math.cos(math.radians(j2))
    j3 = math.degrees(math.atan2(ez - z, x - ex))
    ok = J2_LIMITS[0] <= j2 <= J2_LIMITS[1] and J3_LIMITS[0] <= j3 <= J3_LIMITS[1] and j3 - j2 <= FOLD_LIMIT
    return (j2, j3) if ok else None


# ---------------------------------------------------------------- drawing


def window(
    t: Theme, width: int, height: int, title: str, label: str, body: str, css: str = "", desc: str = "",
) -> str:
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
.hd {{ font-size: 11px; font-weight: 700; letter-spacing: 2px; }}
.p {{ font-size: 13px; fill: {t.fg}; }}
.cur {{ animation: blink 1.1s steps(1) infinite; }}
@keyframes blink {{ 50% {{ opacity: 0; }} }}
@keyframes fade {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
{css}
@media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
</style>
{_terminal_chrome(t, width, height, title)}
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


def under_prompt(t: Theme, command: str, body: str, dy: int = 28) -> str:
    """A prompt line on top and the card body shifted down below it."""
    return prompt(t, 24, 58, command) + f'\n<g transform="translate(0,{dy})">\n{body}\n</g>'


def magician_svg(t: Theme, x: float, y: float, scale: float) -> str:
    """Side view of the Magician with its shoulder joint at (x, y), traced from the real meshes (magician.json).

    The groups .j2, .j3, .lv, .cr and .rd are rotated by CSS; everything else is rigid.
    """
    parts = json.loads((Path(__file__).parent / "magician.json").read_text(encoding="utf-8"))["parts"]
    paint = {
        "shell": ("#8f95ae", "#b3b8cc", "#d0d4e2", "#eceef6") if t.dark else ("#a9afc4", "#cdd1df", "#e9ebf2", "#ffffff"),
        "plate": ("#30344a", "#3a3f57", "#454b66", "#535a78") if t.dark else ("#30354a", "#3b4158", "#474d66", "#555c77"),
        "metal": ("#6b7189", "#868ca4", "#a3a9bf", "#c3c7d8"),
        "led": (t.green,) * 4,
    }
    outline = "#0d0e15" if t.dark else "#4a5070"

    def draw(name: str) -> str:
        return "".join(
            f'<path d="{d}" fill="{outline}" stroke="{outline}" stroke-width="2.4" stroke-linejoin="round"/>' if kind == "edge"
            else f'<path d="{d}" fill="{paint[kind][shade]}" fill-rule="evenodd"/>'
            for kind, shade, d in parts[name]
        )

    # The meshes leave out the passive rod that drives the forearm from the J3 motor; it runs parallel to the rear arm.
    def rod(width: float, color: str) -> str:
        return f'<path d="M0 0V{-REAR_ARM:g}" stroke="{color}" stroke-width="{width}" stroke-linecap="round"/>'

    return (
        f'<g fill-rule="evenodd" transform="translate({x:g},{y:g}) scale({scale:g})">'
        f'<g class="cr"><g transform="translate({CRANK:g},0)"><g class="rd">{rod(10.4, outline)}{rod(8, paint["metal"][0])}</g></g></g>'
        f'<g class="j2"><g transform="translate(0,{-REAR_ARM:g})"><g class="j3">'
        f'<g transform="translate({-FOREARM:g},0)"><g class="lv">{draw("tool")}{draw("wrist")}</g></g>'
        f'{draw("fore")}</g></g>{draw("rear")}</g>'
        f'{draw("turret")}{draw("base")}</g>'
    )


def heatmap_card(user: dict, t: Theme, today: date) -> str:
    """Contribution calendar with a Dobot Magician beside it that sucks up the busiest recent days and drops them in a bin.

    Streaks and key totals sit underneath. Without animation the arm rests beside the grid and every cell is in place.
    """
    calendar = user["contributionsCollection"]["contributionCalendar"]
    weeks = calendar["weeks"]
    width, cell, step, x0, y0 = 1000, 11, 14, 64, 76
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
    # --- the arm: standing on a table right of the grid, reaching left; bin on the table in front of it.
    table, scale, base_x = 252.0, 0.72, 919.0
    shoulder_y = table - SHOULDER_HEIGHT * scale

    def pose(x: float, y: float) -> tuple[float, float] | None:
        return magician_ik((base_x - x) / scale, (shoulder_y - y) / scale)

    def tip(joints: tuple[float, float]) -> tuple[float, float]:
        reach, height = magician_fk(*joints)
        return base_x - reach * scale, shoulder_y - height * scale

    # Pick and place points are where the cup touches: the middle of a cell's top edge.
    hover = 16
    slots = [(743.0 + 15 * n, table - 4 - cell) for n in range(4)]
    reach = [
        (x, y, day) for x, y, day in cells
        if day["contributionCount"] and pose(x + cell / 2, y) and pose(x + cell / 2, y - hover)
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

    rest = (0.0, 60.0)  # rear arm upright, forearm folded: clear of the grid
    # Timeline of (time, joint pose): hover, go down, grip, lift, carry, lower, release, lift.
    keys, events, clock = [(0.0, rest)], [], 0.0

    def move(duration: float, joints: tuple[float, float]) -> None:
        nonlocal clock
        clock = round(clock + duration, 2)
        keys.append((clock, joints))

    move(0.5, rest)
    for k, (x, y, _) in enumerate(picks):
        cx, (sx, sy) = x + cell / 2, slots[k]
        move(1.1, pose(cx, y - hover))
        move(0.4, pose(cx, y))
        grab = clock
        move(0.3, pose(cx, y))
        move(0.3, pose(cx, y - hover))
        move(1.1, pose(sx, sy - hover))
        move(0.4, pose(sx, sy))
        move(0.2, pose(sx, sy))
        events.append((grab, clock))
        move(0.3, pose(sx, sy - hover))
    move(1.0, rest)
    move(1.5, rest)
    period = clock

    def joints_at(time: float) -> tuple[float, float]:
        for (ta, pa), (tb, pb) in zip(keys, keys[1:]):
            if ta <= time <= tb:
                f = 0 if tb == ta else (time - ta) / (tb - ta)
                f = f * f * (3 - 2 * f)  # smoothstep: ease in and out of every move
                return pa[0] + (pb[0] - pa[0]) * f, pa[1] + (pb[1] - pa[1]) * f
        return rest

    samples = [round(n * 0.1, 2) for n in range(round(period / 0.1) + 1)]
    pct = lambda time: f"{100 * time / period:.2f}%"  # noqa: E731
    # The arm faces left, so leaning forward (J2) and pitching down (J3) are both counter-clockwise on screen.
    turns = {
        "j2": lambda j2, j3: -j2,
        "j3": lambda j2, j3: j2 - j3,
        "lv": lambda j2, j3: j3,  # cancels the pitch: the tool stays vertical
        "cr": lambda j2, j3: -j3,
        "rd": lambda j2, j3: j3 - j2,
    }
    anim_css = []
    for name, turn in turns.items():
        angles = [f"{turn(*joints_at(tm)):.1f}" for tm in samples]
        frames = "".join(
            f"{pct(tm)}{{transform:rotate({angles[n]}deg)}}" for n, tm in enumerate(samples)
            if n in (0, len(samples) - 1) or not angles[n - 1] == angles[n] == angles[n + 1]  # drop frames inside a pause
        )
        anim_css.append(
            f".{name} {{ transform-origin: 0 0; transform: rotate({turn(*rest):.1f}deg); animation: {name} {period:.1f}s linear infinite; }}"
            f"@keyframes {name} {{ {frames} }}"
        )
    carried = []
    for k, (grab, drop) in enumerate(events):
        x, y, day = picks[k]
        frames = [f"0%,{pct(grab - 0.05)}{{opacity:0;transform:translate({x + cell / 2:.1f}px,{y:.1f}px)}}"]
        for tm in samples:
            if grab <= tm <= drop:
                ex, ey = tip(joints_at(tm))
                frames.append(f"{pct(tm)}{{opacity:1;transform:translate({ex:.1f}px,{ey:.1f}px)}}")
        place = f"transform:translate({slots[k][0]:.1f}px,{slots[k][1]:.1f}px)"
        frames.append(f"{pct(period - 0.4)}{{opacity:1;{place}}}{pct(period - 0.1)},100%{{opacity:0;{place}}}")
        anim_css.append(f".c{k} {{ opacity: 0; animation: c{k} {period:.1f}s linear infinite; }}")
        anim_css.append(f"@keyframes c{k} {{ {''.join(frames)} }}")
        anim_css.append(
            f".src{k} {{ animation: s{k} {period:.1f}s linear infinite; }}"
            f"@keyframes s{k} {{ 0%,{pct(grab - 0.05)}{{opacity:1}} {pct(grab)},{pct(period - 0.2)}{{opacity:.12}} 100%{{opacity:1}} }}"
        )
        carried.append(
            f'<g class="c{k}"><rect x="{-cell / 2}" y="0" width="{cell}" height="{cell}" rx="2.5" '
            f'fill="{t.level(day["contributionLevel"])}" stroke="{t.fg}" stroke-width="1"/></g>'
        )

    left, right = slots[0][0] - 11, slots[-1][0] + 11
    tray = (
        f'<path d="M700 {table:g}H976" stroke="{t.comment}" stroke-width="2" stroke-linecap="round"/>'
        f'<path d="M{left:g} {table - 13:g}V{table - 2:g}H{right:g}V{table - 13:g}" fill="none" stroke="{t.fg_dim}" stroke-width="2" stroke-linejoin="round"/>'
        f'<text class="m" x="{(left + right) / 2:g}" y="{table + 15:g}" text-anchor="middle">BIN</text>'
        f'<text class="m" x="{base_x:g}" y="{table + 15:g}" text-anchor="middle">Dobot Magician</text>'
    )
    arm = magician_svg(t, base_x, shoulder_y, scale)

    weekdays = "".join(
        f'<text class="m" x="24" y="{y0 + d * step + 10}">{name}</text>' for d, name in ((1, "Mon"), (3, "Wed"), (5, "Fri"))
    )
    footer_y = 256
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
    rule_y, row_y = footer_y + 24, footer_y + 58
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
            *months, weekdays, *groups, tray, arm, *carried,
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
        + (f" An animated Dobot Magician robot arm picks the busiest recent days: {picked_txt}." if picks else "")
    )
    return window(
        t, width, row_y + 40 + 28, f"{PROMPT_HOST}: ~/contributions", f"Contributions of {user['login']}",
        under_prompt(t, "git log --since='1 year ago' | heatmap --arm", body), css, desc,
    )


def hero_card(user: dict, cfg: dict, t: Theme, today: date) -> str:
    """Opening card: avatar under YOLO-style boxes, who I am, stack, current work, languages and links."""
    width, size, ax, ay = 1000, 230, 36, 58
    detections = cfg.get("detections", [])
    accents = (t.blue, t.magenta, t.green, t.orange, t.cyan, t.yellow)
    colors: dict[str, str] = {}
    parts = [f'<clipPath id="pic"><rect x="{ax}" y="{ay}" width="{size}" height="{size}" rx="8"/></clipPath>']
    if user.get("avatarData"):
        parts.append(f'<image href="{user["avatarData"]}" x="{ax}" y="{ay}" width="{size}" height="{size}" clip-path="url(#pic)"/>')
    else:
        parts.append(
            f'<rect x="{ax}" y="{ay}" width="{size}" height="{size}" rx="8" fill="{t.bg_dark}"/>'
            f'<text x="{ax + size / 2}" y="{ay + size / 2 + 24}" text-anchor="middle" font-size="72" fill="{t.blue}">'
            f'{escape(user["login"][0].upper())}</text>'
        )
        detections = []
    parts.append(f'<g clip-path="url(#pic)"><rect class="scan" x="{ax}" y="{ay}" width="{size}" height="2" fill="{t.cyan}" opacity=".7"/></g>')
    for i, det in enumerate(detections):
        color = colors.setdefault(det["label"], accents[len(colors) % len(accents)])
        x, y, w, h = det["box"]
        bx, by, bw, bh = ax + x * size, ay + y * size, w * size, h * size
        tag = f"{det['label']} {det['conf']:.2f}"
        ty = by - 15 if by - 15 >= ay else by  # tag above the box, or inside at the top edge
        parts.append(
            f'<g class="det" style="animation-delay:{300 + i * 300}ms">'
            f'<rect class="draw" style="animation-delay:{300 + i * 300}ms" x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
            f'fill="none" stroke="{color}" stroke-width="2" pathLength="1"/>'
            f'<rect x="{bx:.1f}" y="{ty:.1f}" width="{len(tag) * 6.6 + 8:.1f}" height="15" fill="{color}"/>'
            f'<text class="tag" x="{bx + 4:.1f}" y="{ty + 11:.1f}" fill="{t.bg}">{escape(tag)}</text></g>'
        )
    if detections:
        parts.append(f'<text class="cap" x="{ax}" y="{ay + size + 22}">yolov8n · {escape(detection_summary(detections))}</text>')

    rx = 300
    name = cfg.get("name") or user.get("name") or user["login"]
    parts.append(f'<text class="nm" x="{rx}" y="96">{escape(name)}</text>')
    if cfg.get("handle"):
        parts.append(f'<text class="hn" x="{rx + round(len(name) * 23.4) + 4}" y="96">@{escape(cfg["handle"])}</text>')
    if cfg.get("role"):
        parts.append(f'<text class="role" x="{rx}" y="122">{escape(cfg["role"])}</text>')
    if cfg.get("quote"):
        parts.append(f'<text class="q" x="{rx}" y="148">"{escape(_short(cfg["quote"], 92))}"</text>')
    y = 180
    for key, value in cfg.get("fields", []):
        rows = wrap_list(value, 78)
        parts.append(f'<text class="k" x="{rx}" y="{y}">{escape(key)}</text>')
        for j, row in enumerate(rows):
            parts.append(f'<text class="v" x="{rx + 104}" y="{y + j * 18}">{escape(row)}</text>')
        y += len(rows) * 18 + 4

    summary = [f"{name} (@{cfg.get('handle') or user['login']})" + (f", {cfg['role']}." if cfg.get("role") else ".")]
    summary += [f"{k}: {v}" for k, v in cfg.get("fields", [])]
    status = now_training(user.get("commits") or [], user["login"], today)
    if status:
        y += 10
        days = "".join(
            f'<rect class="ep" style="animation-delay:{600 + d * 100}ms" x="{rx + 132 + d * 14}" y="{y - 10}" width="11" height="11" rx="2" '
            f'fill="{t.green if active else t.line}"/>'
            for d, active in enumerate(status["days"])
        )
        last = status["last"].astimezone(TIMEZONE).strftime("%b %d")
        parts.append(
            f'<text class="hd" x="{rx}" y="{y}" fill="{t.comment}"><tspan class="cur" fill="{t.green}">▶</tspan> NOW TRAINING</text>'
            f'{days}<text class="lg" x="{rx + 238}" y="{y}"><tspan fill="{t.blue}" font-weight="700">{escape(_short(status["repo"], 28))}</tspan>'
            f" · epoch {sum(status['days'])}/7 · last commit {last}</text>"
        )
        summary.append(f"Now training {status['repo']}: active {sum(status['days'])} of the last 7 days, last commit {last}.")
        y += 14

    langs = [(n, size_, readable(c or t.comment, t)) for n, size_, c in language_totals(user)]
    total = sum(sz for _, sz, _ in langs)
    if total:
        y += 10
        bar_w, x = 660, float(rx)
        shown = langs[:5]
        rest = sum(sz for _, sz, _ in langs[5:])
        segs = []
        for _, sz, color in shown + ([("Other", rest, t.comment)] if rest else []):
            segs.append(f'<rect x="{x:.1f}" y="{y}" width="{bar_w * sz / total:.1f}" height="8" fill="{color}"/>')
            x += bar_w * sz / total
        parts.append(
            f'<clipPath id="bar"><rect x="{rx}" y="{y}" width="{bar_w}" height="8" rx="4"/></clipPath>'
            f'<g class="grow" clip-path="url(#bar)">{"".join(segs)}</g>'
        )
        lx = rx
        for lang, sz, color in shown:
            label = f"{lang} {100 * sz / total:.0f}%"
            parts.append(
                f'<circle cx="{lx + 4}" cy="{y + 20}" r="4" fill="{color}"/><text class="lg" x="{lx + 13}" y="{y + 24}">{escape(label)}</text>'
            )
            lx += 13 + len(label) * 7.2 + 18
        summary.append("Languages: " + ", ".join(f"{n} {100 * sz / total:.0f}%" for n, sz, _ in shown) + ".")
        y += 36

    links = [*cfg.get("links", []), f"uptime {uptime(user['createdAt'], today)}"]
    y = max(y + 28, ay + size + 50)
    spans = "".join(
        (f'<tspan fill="{t.comment}" dx="14">·</tspan><tspan dx="14"' if i else "<tspan")
        + f' fill="{t.fg_dim if i == len(links) - 1 else t.cyan}">{escape(link)}</tspan>'
        for i, link in enumerate(links)
    )
    parts.append(f'<text class="lk" x="{rx}" y="{y}">{spans}</text>')
    if cfg.get("links"):
        summary.append("Links: " + ", ".join(cfg["links"]) + ".")
    css = (
        f".nm {{ font-size: 34px; font-weight: 800; fill: {t.fg}; letter-spacing: 3px; }}\n"
        f".hn {{ font-size: 16px; fill: {t.blue}; }}\n.role {{ font-size: 14px; fill: {t.cyan}; }}\n"
        f".q {{ font-size: 12px; font-style: italic; fill: {t.comment}; }}\n"
        f".k {{ font-size: 12px; font-weight: 700; fill: {t.magenta}; }}\n.v {{ font-size: 12px; fill: {t.fg}; }}\n"
        f".lg, .lk {{ font-size: 12px; fill: {t.fg_dim}; }}\n.cap {{ font-size: 11px; fill: {t.comment}; }}\n"
        ".tag { font-size: 11px; font-weight: 700; }\n.det, .ep { animation: fade .4s ease-out both; }\n"
        ".draw { stroke-dasharray: 1; animation: draw .7s ease-out both; }\n@keyframes draw { from { stroke-dashoffset: 1; } }\n"
        f".scan {{ animation: scan 3.2s linear infinite; }}\n@keyframes scan {{ to {{ transform: translateY({size - 2}px); }} }}\n"
        ".grow { animation: grow 1s cubic-bezier(.2,.8,.2,1) both; transform-box: fill-box; transform-origin: left center; }\n"
        "@keyframes grow { from { transform: scaleX(0); } }"
    )
    return window(
        t, width, y + 26 + 28, f"{PROMPT_HOST}: ~", f"About {name}",
        under_prompt(t, "whoami --verbose", "\n".join(parts)), css, " ".join(summary),
    )


def htop_card(user: dict, t: Theme, today: date) -> str:
    """Projects as processes: the busiest repos of the last 90 days, topped up with pinned ones."""
    commits = user.get("commits") or []
    busy = busiest_repos(commits, user["login"], today)
    by_name = {r["name"]: r for r in user["repositories"]["nodes"]}
    counts = dict(busy)
    rows = [by_name[name] for name, _ in busy if name in by_name]
    rows += [r for r in pick_projects(user) if r["name"] not in counts]
    rows = rows[:6]
    size = {r["name"]: sum(e["size"] for e in r["languages"]["edges"]) for r in user["repositories"]["nodes"]}
    top = max([counts.get(r["name"], 0) for r in rows] + [1])

    load = load_average(commits, today)
    meters = (
        f'<text class="c" x="24" y="88"><tspan fill="{t.cyan}">Tasks:</tspan> {user["repositories"]["totalCount"]} repos, '
        f'<tspan fill="{t.green}">{len(busy)} running</tspan>'
        f'<tspan fill="{t.cyan}" dx="24">Load average:</tspan> {load[0]:.2f} {load[1]:.2f} {load[2]:.2f}'
        f'<tspan fill="{t.cyan}" dx="24">Uptime:</tspan> {uptime(user["createdAt"], today)}</text>'
    )
    header_y = 116
    columns = ((24, "PID"), (84, "STAR"), (144, "CPU% (commits 90d)"), (360, "MEM"), (436, "LANG"), (556, "COMMAND"))
    parts = [
        prompt(t, 24, 58, "htop --user suriyen --sort-key PERCENT_CPU"),
        meters,
        f'<rect x="16" y="{header_y - 14}" width="968" height="20" fill="{t.green}"/>',
        *(f'<text class="hh" x="{x}" y="{header_y}" fill="{t.bg}">{label}</text>' for x, label in columns),
    ]
    for i, repo in enumerate(rows):
        y = header_y + 26 + i * 24
        n = counts.get(repo["name"], 0)
        filled = round(12 * n / top)
        lang = repo.get("primaryLanguage") or {}
        color = readable(lang.get("color") or t.comment, t)
        name = _short(repo["name"], 30)
        desc = _short(repo.get("description") or "", max(0, 50 - len(name)))
        selected = f'<rect x="16" y="{y - 15}" width="968" height="22" fill="{t.line}" opacity=".6"/>' if i == 0 else ""
        parts.append(
            f'<g class="row" style="animation-delay:{i * 90}ms">{selected}'
            f'<text class="c" x="24" y="{y}">{1000 + i * 37}</text>'
            f'<text class="c" x="84" y="{y}" fill="{t.yellow}">★{repo["stargazerCount"]}</text>'
            f'<text class="c" x="144" y="{y}">[<tspan fill="{t.green}">{"|" * filled}</tspan>'
            f'<tspan fill="{t.line}">{"·" * (12 - filled)}</tspan>]<tspan dx="10">{n}</tspan></text>'
            f'<text class="c" x="360" y="{y}">{size.get(repo["name"], 0) / 1024:,.0f}K</text>'
            f'<circle cx="440" cy="{y - 4}" r="4" fill="{color}"/><text class="c" x="450" y="{y}">{escape(lang.get("name", "-"))}</text>'
            f'<text class="c" x="556" y="{y}"><tspan fill="{t.blue}" font-weight="700">{escape(name)}</tspan>'
            + (f'<tspan fill="{t.comment}" dx="10">{escape(desc)}</tspan>' if desc else "")
            + "</text></g>"
        )
    y = header_y + 26 + len(rows) * 24 + 10
    x = 16.0
    for key, label in (("F1", "Help"), ("F3", "Search"), ("F5", "Tree"), ("F6", "SortBy"), ("F9", "Kill"), ("F10", "Quit")):
        kw, lw = len(key) * 7.8, len(label) * 7.8 + 10
        parts.append(
            f'<text class="c" x="{x:.1f}" y="{y + 6}" fill="{t.fg}">{key}</text>'
            f'<rect x="{x + kw + 1:.1f}" y="{y - 8}" width="{lw:.1f}" height="18" fill="{t.cyan}"/>'
            f'<text class="c" x="{x + kw + 6:.1f}" y="{y + 6}" fill="{t.bg}">{label}</text>'
        )
        x += kw + lw + 14
    css = (
        ".c { font-size: 13px; }\n.hh { font-size: 12px; font-weight: 700; }\n"
        ".row { animation: fade .45s ease-out both; }"
    )
    desc = "; ".join(f"{r['name']}: {counts.get(r['name'], 0)} commits in 90 days" for r in rows) or "No repositories yet."
    # Default text color on a group, so per-element fill attributes still win (a CSS fill would override them).
    body = f'<g fill="{t.fg_dim}">\n' + "\n".join(parts) + "\n</g>"
    return window(t, 1000, y + 30, f"{PROMPT_HOST}: htop", f"Projects of {user['login']} as processes", body, css, desc)


def pacman_card(roadmap: dict, t: Theme, today: date) -> str:
    """What I am learning, as a `pacman -Syu` run; progress comes from scripts/roadmap.json."""
    packages = roadmap.get("packages", [])
    parts = [
        prompt(t, 24, 58, "sudo pacman -Syu --needed skills"),
        f'<text class="c" x="24" y="88"><tspan fill="{t.blue}" font-weight="700">::</tspan>'
        f'<tspan fill="{t.fg}" font-weight="700" dx="8">Starting full skill upgrade...</tspan></text>',
        f'<text class="c" x="24" y="110"><tspan fill="{t.blue}" font-weight="700">::</tspan>'
        f'<tspan fill="{t.fg}" dx="8">Retrieving packages...</tspan></text>',
    ]
    bar_x, bar_w = 560, 300
    version = today.strftime("%Y.%m")
    for i, pkg in enumerate(packages):
        y = 140 + i * 26
        pct = max(0, min(100, int(pkg.get("progress", 0))))
        parts.append(
            f'<g class="row" style="animation-delay:{i * 120}ms">'
            f'<text class="c" x="40" y="{y}" fill="{t.fg}">{escape(pkg["name"])}-<tspan fill="{t.comment}">{version}</tspan></text>'
            f'<text class="d" x="236" y="{y}">{escape(_short(pkg.get("desc", ""), 42))}</text>'
            f'<text class="c" x="{bar_x - 10}" y="{y}" text-anchor="end">[</text>'
            f'<rect x="{bar_x}" y="{y - 10}" width="{bar_w}" height="11" fill="{t.line}" opacity=".5"/>'
            f'<rect class="fill" style="animation-delay:{300 + i * 250}ms" x="{bar_x}" y="{y - 10}" width="{bar_w * pct / 100:.0f}" height="11" fill="{t.green}"/>'
            f'<text class="c" x="{bar_x + bar_w + 10}" y="{y}">]<tspan dx="10">{pct}%</tspan></text></g>'
        )
    y = 140 + len(packages) * 26 + 10
    if roadmap.get("note"):
        parts.append(
            f'<text class="c" x="24" y="{y}"><tspan fill="{t.yellow}" font-weight="700">warning:</tspan>'
            f'<tspan dx="8">{escape(roadmap["note"])}</tspan></text>'
        )
        y += 24
    css = (
        f".c {{ font-size: 13px; }}\n.d {{ font-size: 12px; fill: {t.comment}; }}\n"
        ".row { animation: fade .45s ease-out both; }\n"
        ".fill { animation: grow 1.6s ease-out both; transform-box: fill-box; transform-origin: left center; }\n"
        "@keyframes grow { from { transform: scaleX(0); } }"
    )
    desc = "Learning: " + "; ".join(f"{p.get('desc') or p['name']} ({p.get('progress', 0)}%)" for p in packages) + "."
    body = f'<g fill="{t.fg_dim}">\n' + "\n".join(parts) + "\n</g>"
    return window(t, 1000, y, f"{PROMPT_HOST}: ~", "Roadmap", body, css, desc)


def render_all(user: dict, config: dict, t: Theme, today: date) -> dict[str, str]:
    """All cards for one theme. config: {"hero": {...} | None, "roadmap": {...} | None} (scripts/*.json)."""
    cards = {"heatmap": heatmap_card(user, t, today)}
    # A card whose data could not be fetched is skipped, so the last good copy stays in the repo.
    if user.get("commits") is not None:
        cards["projects"] = htop_card(user, t, today)
    if config.get("roadmap"):
        cards["roadmap"] = pacman_card(config["roadmap"], t, today)
    if config.get("hero"):
        cards["hero"] = hero_card(user, config["hero"], t, today)
    return {f"{name}{t.suffix}.svg": svg for name, svg in cards.items()}


def load_config(directory: Path) -> dict:
    return {
        "hero": load_json(directory / "hero.json"),
        "roadmap": load_json(directory / "roadmap.json"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "suriyen-creator"))
    parser.add_argument("--out", default="assets/cards", type=Path)
    parser.add_argument("--config", default=Path(__file__).parent, type=Path,
                        help="directory with hero.json and roadmap.json")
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
