#!/usr/bin/env python3
"""Render TokyoNight terminal-style GitHub profile cards as static SVGs.

Cards written to the output directory:
  stats.svg      key numbers in a fastfetch-like layout
  heatmap.svg    contribution calendar for the last year
  languages.svg  language share across public, non-fork repositories

Standard library only. Needs a token in GITHUB_TOKEN or GH_TOKEN;
the Actions-provided token is enough for public data.

  GH_TOKEN="$(gh auth token)" python3 scripts/generate_cards.py --user suriyen-creator
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path

API = "https://api.github.com/graphql"

# TokyoNight (night) palette
BG = "#1a1b26"
BG_DARK = "#16161e"
LINE = "#292e42"
FG = "#c0caf5"
FG_DIM = "#a9b1d6"
COMMENT = "#565f89"
BLUE = "#7aa2f7"
CYAN = "#7dcfff"
MAGENTA = "#bb9af7"
GREEN = "#9ece6a"
YELLOW = "#e0af68"
RED = "#f7768e"

LEVELS = {
    "NONE": "#232433",
    "FIRST_QUARTILE": "#2e3c64",
    "SECOND_QUARTILE": "#3d59a1",
    "THIRD_QUARTILE": "#7aa2f7",
    "FOURTH_QUARTILE": "#7dcfff",
}

FONT = "'JetBrains Mono','Fira Code','Cascadia Code','SF Mono',Consolas,'Liberation Mono',Menlo,monospace"
PROMPT_HOST = "suriyen@workstation"

QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    login
    createdAt
    followers { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER,
                 privacy: PUBLIC, isFork: false) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        stargazerCount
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


def graphql(token: str, variables: dict) -> dict:
    body = json.dumps({"query": QUERY, "variables": variables}).encode()
    req = urllib.request.Request(
        API,
        data=body,
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "profile-cards-generator",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as err:
        sys.exit(f"GitHub API returned HTTP {err.code}: {err.read().decode(errors='replace')[:300]}")
    if payload.get("errors"):
        sys.exit(f"GitHub API error: {payload['errors'][0].get('message')}")
    if not payload.get("data", {}).get("user"):
        sys.exit(f"User {variables['login']!r} not found")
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
    return user


# ---------------------------------------------------------------- drawing


def window(width: int, height: int, title: str, label: str, body: str, css: str = "") -> str:
    """Terminal window chrome around a card body."""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">
<title>{escape(label)}</title>
<style>
text {{ font-family: {FONT}; }}
.tb {{ font-size: 12px; fill: {COMMENT}; }}
.p {{ font-size: 13px; fill: {FG}; }}
.cur {{ animation: blink 1.1s steps(1) infinite; }}
@keyframes blink {{ 50% {{ opacity: 0; }} }}
@keyframes fade {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
{css}
@media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
</style>
<clipPath id="win"><rect width="{width}" height="{height}" rx="10"/></clipPath>
<g clip-path="url(#win)">
<rect width="{width}" height="{height}" fill="{BG}"/>
<rect width="{width}" height="30" fill="{BG_DARK}"/>
<rect y="30" width="{width}" height="1" fill="{LINE}"/>
</g>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="9.5" fill="none" stroke="{LINE}"/>
<circle cx="18" cy="15" r="5" fill="{RED}"/>
<circle cx="35" cy="15" r="5" fill="{YELLOW}"/>
<circle cx="52" cy="15" r="5" fill="{GREEN}"/>
<text class="tb" x="{width / 2:g}" y="19" text-anchor="middle">{escape(title)}</text>
{body}
</svg>
"""


def prompt(x: int, y: int, command: str) -> str:
    """A shell prompt line followed by a blinking block cursor."""
    text = (
        f'<text class="p" x="{x}" y="{y}">'
        f'<tspan fill="{GREEN}">{PROMPT_HOST}</tspan><tspan fill="{FG}">:</tspan>'
        f'<tspan fill="{BLUE}">~</tspan><tspan fill="{FG}">$ {escape(command)}</tspan></text>'
    )
    # Monospace advance is ~0.6em; the cursor sits one cell after the command.
    cursor_x = x + round((len(PROMPT_HOST) + 3 + len(command) + 1) * 13 * 0.6)
    return text + f'\n<rect class="cur" x="{cursor_x}" y="{y - 11}" width="8" height="14" fill="{FG_DIM}"/>'


def uptime(created_at: str, today: date) -> str:
    created = datetime.fromisoformat(created_at.replace("Z", "+00:00")).date()
    months = (today.year - created.year) * 12 + (today.month - created.month)
    if today.day < created.day:
        months -= 1
    if months <= 0:
        return f"{(today - created).days}d"
    years, months = divmod(months, 12)
    return f"{years}y {months}mo" if years else f"{months}mo"


def stats_card(user: dict, today: date) -> str:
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
    for col, (items, x_label, x_value, color) in enumerate(
        ((left, 24, 228, CYAN), (right, 268, 471, MAGENTA))
    ):
        for i, (label, value) in enumerate(items):
            y = 92 + i * 26
            rows.append(
                f'<g class="row" style="animation-delay:{(col * 4 + i) * 70}ms">'
                f'<text class="k" x="{x_label}" y="{y}" fill="{color}">{escape(label)}</text>'
                f'<text class="v" x="{x_value}" y="{y}" text-anchor="end">{escape(str(value))}</text></g>'
            )
    body = "\n".join([prompt(24, 58, "ghfetch --stats"), *rows])
    css = (
        f".k {{ font-size: 13px; }}\n.v {{ font-size: 14px; font-weight: 700; fill: {FG}; }}\n"
        ".row { animation: fade .45s ease-out both; }"
    )
    return window(495, 195, f"{PROMPT_HOST}: ~/stats", f"GitHub stats for {user['login']}", body, css)


def heatmap_card(user: dict) -> str:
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
        rects = []
        for day in days:
            fill = LEVELS.get(day["contributionLevel"], LEVELS["NONE"])
            rects.append(
                f'<rect x="{x0 + w * step}" y="{y0 + day["weekday"] * step}" width="{cell}" height="{cell}" '
                f'rx="3" fill="{fill}"><title>{day["date"]}: {day["contributionCount"]}</title></rect>'
            )
        groups.append(f'<g class="wk" style="animation-delay:{w * 14}ms">{"".join(rects)}</g>')

    weekdays = "".join(
        f'<text class="m" x="24" y="{y0 + d * step + 10}">{name}</text>'
        for d, name in ((1, "Mon"), (3, "Wed"), (5, "Fri"))
    )
    width = 1000
    footer_y = y0 + 7 * step + 22
    total = calendar["totalContributions"]
    days = [d for wk in weeks for d in wk["contributionDays"]]
    best = max(days, key=lambda d: d["contributionCount"], default=None)
    summary = f"{total} contributions in the last year"
    if best and best["contributionCount"]:
        best_day = datetime.strptime(best["date"], "%Y-%m-%d").strftime("%b %d")
        summary += f"  ·  busiest day {best_day} ({best['contributionCount']})"
    legend_x = width - 24 - (5 * step + 34)
    legend = (
        f'<text class="m" x="{legend_x - 8}" y="{footer_y}" text-anchor="end">less</text>'
        + "".join(
            f'<rect x="{legend_x + i * step}" y="{footer_y - 11}" width="{cell}" height="{cell}" rx="3" fill="{c}"/>'
            for i, c in enumerate(LEVELS.values())
        )
        + f'<text class="m" x="{legend_x + 5 * step + 4}" y="{footer_y}">more</text>'
    )
    body = "\n".join(
        [
            prompt(24, 58, "git log --since='1 year ago' | heatmap"),
            *months,
            weekdays,
            *groups,
            f'<text class="s" x="24" y="{footer_y}">{escape(summary)}</text>',
            legend,
        ]
    )
    css = (
        f".m {{ font-size: 11px; fill: {COMMENT}; }}\n.s {{ font-size: 12px; fill: {FG_DIM}; }}\n"
        ".wk { animation: fade .5s ease-out both; }"
    )
    return window(width, footer_y + 22, f"{PROMPT_HOST}: ~/activity", f"Contribution heatmap for {user['login']}", body, css)


def readable(color: str, min_luminance: float = 0.12) -> str:
    """Lift very dark language colors (PowerShell, Lua, ...) so they show on the dark card."""
    def luminance(rgb: tuple) -> float:
        lin = [(c / 255) / 12.92 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    rgb = tuple(int(color.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    target = tuple(int(FG.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    for _ in range(20):  # blend toward the foreground in 5% steps
        if luminance(rgb) >= min_luminance:
            break
        rgb = tuple(round(c + (t - c) * 0.05) for c, t in zip(rgb, target))
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def languages_card(user: dict, top: int = 7) -> str:
    totals: dict[str, list] = {}
    for repo in user["repositories"]["nodes"]:
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            entry = totals.setdefault(name, [0, readable(edge["node"]["color"] or COMMENT)])
            entry[0] += edge["size"]
    ranked = sorted(totals.items(), key=lambda kv: kv[1][0], reverse=True)
    grand = sum(size for _, (size, _) in ranked)
    shown = ranked[:top]
    rest = sum(size for _, (size, _) in ranked[top:])
    if rest:
        shown.append(("Other", [rest, COMMENT]))

    width, x0, bar_w = 1000, 24, 952
    parts, items = [], []
    if grand:
        x = float(x0)
        for i, (name, (size, color)) in enumerate(shown):
            w = bar_w * size / grand
            parts.append(f'<rect x="{x:.2f}" y="76" width="{w:.2f}" height="10" fill="{color}"/>')
            x += w
            col, row = i % 4, i // 4
            cx, cy = x0 + col * 238, 118 + row * 28
            pct = 100 * size / grand
            items.append(
                f'<circle cx="{cx + 5}" cy="{cy - 4}" r="5" fill="{color}"/>'
                f'<text class="n" x="{cx + 18}" y="{cy}">{escape(name)}</text>'
                f'<text class="pc" x="{cx + 214}" y="{cy}" text-anchor="end">{pct:.1f}%</text>'
            )
        bar = (
            f'<clipPath id="bar"><rect x="{x0}" y="76" width="{bar_w}" height="10" rx="5"/></clipPath>'
            f'<g class="grow" clip-path="url(#bar)">{"".join(parts)}</g>'
        )
    else:
        bar = f'<text class="n" x="{x0}" y="90">no language data yet</text>'
    rows = (len(shown) + 3) // 4
    height = 118 + max(rows, 1) * 28 + 6
    body = "\n".join([prompt(24, 58, f"linguist --by-bytes --top {top}"), bar, *items])
    css = (
        f".n {{ font-size: 13px; fill: {FG}; }}\n.pc {{ font-size: 13px; fill: {COMMENT}; }}\n"
        ".grow { animation: grow 1s cubic-bezier(.2,.8,.2,1) both; transform-box: fill-box; transform-origin: left center; }\n"
        "@keyframes grow { from { transform: scaleX(0); } }"
    )
    return window(width, height, f"{PROMPT_HOST}: ~/languages", f"Top languages for {user['login']}", body, css)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "suriyen-creator"))
    parser.add_argument("--out", default="assets/cards", type=Path)
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        sys.exit("Set GITHUB_TOKEN or GH_TOKEN (e.g. GH_TOKEN=\"$(gh auth token)\")")

    user = fetch(args.user, token)
    today = datetime.now(timezone.utc).date()
    args.out.mkdir(parents=True, exist_ok=True)
    cards = {
        "stats.svg": stats_card(user, today),
        "heatmap.svg": heatmap_card(user),
        "languages.svg": languages_card(user),
    }
    for name, svg in cards.items():
        (args.out / name).write_text(svg, encoding="utf-8")
        print(f"wrote {args.out / name}")


if __name__ == "__main__":
    main()
