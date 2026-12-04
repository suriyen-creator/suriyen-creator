"""Offline tests for scripts/generate_cards.py (no network, stdlib only).

Run: python3 -m unittest discover -s tests
"""

import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import generate_cards as gc  # noqa: E402

TODAY = date(2026, 12, 3)
SVG_NS = "{http://www.w3.org/2000/svg}"
PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def commit(repo: str, at: str, msg: str, sha: str = "abc1234") -> dict:
    return {"repo": repo, "at": utc(at), "msg": msg, "sha": sha}


def config() -> dict:
    return gc.load_config(Path(gc.__file__).parent)


def calendar_weeks(start: date, counts: list) -> list:
    """Group consecutive days into GitHub-style weeks (Sunday = weekday 0)."""
    levels = ["NONE", "FIRST_QUARTILE", "SECOND_QUARTILE", "THIRD_QUARTILE", "FOURTH_QUARTILE"]
    weeks, current = [], []
    for i, count in enumerate(counts):
        day = start + timedelta(days=i)
        weekday = (day.weekday() + 1) % 7
        if weekday == 0 and current:
            weeks.append({"contributionDays": current})
            current = []
        current.append(
            {"date": day.isoformat(), "weekday": weekday, "contributionCount": count,
             "contributionLevel": levels[min(count, 4)]}
        )
    if current:
        weeks.append({"contributionDays": current})
    return weeks


def fixture_user() -> dict:
    start = TODAY - timedelta(days=370)
    counts = [(i * 7) % 5 if i % 3 else 0 for i in range(371)]
    repo = lambda name, lang, color, pushed, desc=None: {  # noqa: E731
        "name": name, "description": desc, "stargazerCount": 1, "pushedAt": f"{pushed}T10:00:00Z",
        "primaryLanguage": {"name": lang, "color": color},
        "languages": {"edges": [{"size": 1000, "node": {"name": lang, "color": color}}]},
    }
    return {
        "login": "octo",
        "name": "Octo <Cat> & Co",
        "bio": "builds robots\nthat see",
        "websiteUrl": "https://example.dev/",
        "location": None,
        "avatarData": PIXEL,
        "createdAt": "2025-09-14T08:00:00Z",
        "followers": {"totalCount": 3},
        "pullRequests": {"totalCount": 2},
        "issues": {"totalCount": 1},
        "pinnedItems": {"nodes": []},
        "repositories": {
            "totalCount": 3,
            "nodes": [
                repo("octo", "Python", "#3572A5", "2026-12-02"),
                repo("robot-arm", "Python", "#3572A5", "2026-11-29", "Dobot control with YOLO"),
                repo("dotfiles", "PowerShell", "#012456", "2026-11-02"),
            ],
        },
        "contributionsCollection": {
            "totalCommitContributions": 42,
            "contributionCalendar": {"totalContributions": sum(counts), "weeks": calendar_weeks(start, counts)},
        },
        "allDays": {start + timedelta(days=i): c for i, c in enumerate(counts)},
        "commits": [
            commit("robot-arm", "2026-12-02T18:30:00", "feat(arm): add <gripper> & suction", "1111111"),
            commit("octo", "2026-12-02T10:00:00", "docs: profile", "2222222"),
            commit("robot-arm", "2026-11-30T16:10:00", "fix: home position drift", "3333333"),
            commit("dotfiles", "2026-11-29T02:00:00", "tweak fish prompt", "4444444"),
        ],
        "events": [
            {"type": "PushEvent", "repo": {"name": "octo/robot-arm"}, "created_at": "2026-11-29T10:00:00Z", "payload": {}},
            {"type": "PushEvent", "repo": {"name": "octo/robot-arm"}, "created_at": "2026-11-29T09:00:00Z", "payload": {}},
            {"type": "PushEvent", "repo": {"name": "octo/octo"}, "created_at": "2026-11-28T09:00:00Z", "payload": {}},
            {"type": "IssuesEvent", "repo": {"name": "other/lib"}, "created_at": "2026-11-25T09:00:00Z",
             "payload": {"action": "opened"}},
            {"type": "PullRequestEvent", "repo": {"name": "octo/robot-arm"}, "created_at": "2026-11-24T09:00:00Z",
             "payload": {"action": "closed", "pull_request": {"merged": True}}},
            {"type": "DeleteEvent", "repo": {"name": "octo/robot-arm"}, "created_at": "2026-11-23T09:00:00Z", "payload": {}},
        ],
    }


class StreakTests(unittest.TestCase):
    def test_streak_running_through_today(self):
        days = {TODAY - timedelta(days=i): 1 for i in range(3)}
        s = gc.compute_streaks(days, TODAY)
        self.assertEqual(s["current"], 3)
        self.assertEqual(s["current_range"], (TODAY - timedelta(days=2), TODAY))

    def test_empty_today_does_not_break_streak(self):
        days = {TODAY: 0, TODAY - timedelta(days=1): 2, TODAY - timedelta(days=2): 1, TODAY - timedelta(days=3): 0}
        s = gc.compute_streaks(days, TODAY)
        self.assertEqual(s["current"], 2)
        self.assertEqual(s["longest"], 2)
        self.assertEqual(s["total"], 3)

    def test_longest_streak_range(self):
        base = date(2026, 10, 14)
        days = {base + timedelta(days=i): (1 if i < 4 else 0) for i in range(10)}
        days[base + timedelta(days=6)] = 1
        s = gc.compute_streaks(days, base + timedelta(days=20))
        self.assertEqual(s["longest"], 4)
        self.assertEqual(s["longest_range"], (base, base + timedelta(days=3)))
        self.assertEqual(s["current"], 0)
        self.assertEqual(s["last"], base + timedelta(days=6))

    def test_no_activity(self):
        s = gc.compute_streaks({}, TODAY)
        self.assertEqual((s["total"], s["current"], s["longest"], s["first"]), (0, 0, 0, None))


class HelperTests(unittest.TestCase):
    def test_uptime(self):
        self.assertEqual(gc.uptime("2025-09-14T08:00:00Z", TODAY), "1y 2mo")
        self.assertEqual(gc.uptime("2026-11-30T00:00:00Z", TODAY), "3d")
        self.assertEqual(gc.uptime("2026-06-01T00:00:00Z", TODAY), "6mo")

    def test_readable_reaches_contrast_on_both_themes(self):
        for theme, color in ((gc.NIGHT, "#012456"), (gc.DAY, "#f1e05a")):
            fixed = gc.readable(color, theme)
            self.assertNotEqual(fixed, color)
            self.assertGreaterEqual(gc.contrast(fixed, theme.bg), 3.0)

    def test_readable_keeps_colors_that_already_work(self):
        self.assertEqual(gc.readable("#7aa2f7", gc.NIGHT), "#7aa2f7")
        self.assertEqual(gc.readable("#2e7de9", gc.DAY), "#2e7de9")

    def test_summarize_events_groups_and_filters(self):
        lines = gc.summarize_events(fixture_user()["events"], "octo")
        self.assertEqual(
            lines,
            [
                ("2026-11-24", "pr merged", "robot-arm", 1),
                ("2026-11-25", "issue opened", "other/lib", 1),
                ("2026-11-29", "push", "robot-arm", 2),
            ],
        )

    def test_summarize_events_limit_keeps_newest(self):
        events = [
            {"type": "WatchEvent", "repo": {"name": f"x/r{i}"}, "created_at": f"2026-11-{20 - i:02d}T00:00:00Z", "payload": {}}
            for i in range(10)
        ]
        lines = gc.summarize_events(events, "octo", limit=3)
        self.assertEqual([repo for _, _, repo, _ in lines], ["x/r2", "x/r1", "x/r0"])

    def test_pick_projects_prefers_pins_and_skips_profile_repo(self):
        user = fixture_user()
        self.assertEqual([r["name"] for r in gc.pick_projects(user)], ["robot-arm", "dotfiles"])
        user["pinnedItems"]["nodes"] = [{}, user["repositories"]["nodes"][2]]
        self.assertEqual([r["name"] for r in gc.pick_projects(user)], ["dotfiles"])


class CommitTests(unittest.TestCase):
    def test_punchcard_uses_local_time(self):
        # 18:30 UTC on Wednesday Dec 2 is 01:30 on Thursday in Thailand (UTC+7).
        grid = gc.commit_punchcard([commit("r", "2026-12-02T18:30:00", "x")])
        self.assertEqual(grid[4][1], 1)
        self.assertEqual(sum(map(sum, grid)), 1)

    def test_chronotype_picks_busiest_band_across_midnight(self):
        commits = [commit("r", f"2026-12-0{d}T{h}:00:00", "x") for d in (1, 2) for h in ("17", "18")]  # 00-01 local
        commits.append(commit("r", "2026-12-03T03:00:00", "x"))  # 10:00 local
        label, pct, start, end = gc.chronotype(gc.commit_punchcard(commits))
        self.assertEqual((label, pct, start, end), ("night owl", 80, 23, 5))
        self.assertIsNone(gc.chronotype([[0] * 24 for _ in range(7)]))

    def test_recent_commits_skips_profile_repo_and_limits(self):
        picked = gc.recent_commits(fixture_user()["commits"], "octo", limit=2)
        self.assertEqual([c["sha"] for c in picked], ["1111111", "3333333"])

    def test_commit_type(self):
        self.assertEqual(gc.commit_type("feat(arm)!: drop python 3.8"), "feat")
        self.assertEqual(gc.commit_type("Fix: typo"), "fix")
        self.assertIsNone(gc.commit_type("update readme: wording"))
        self.assertIsNone(gc.commit_type("Kiro: tasks 1-4"))

    def test_detection_summary_and_wrap(self):
        dets = [{"label": "face"}, {"label": "hand"}, {"label": "hand"}]
        self.assertEqual(gc.detection_summary(dets), "1 face, 2 hands")
        self.assertEqual(gc.wrap_list("aa · bb · cc", 7), ["aa · bb", "cc"])
        self.assertEqual(gc.wrap_list("a-very-long-item", 4), ["a-very-long-item"])


class RenderTests(unittest.TestCase):
    def test_every_card_is_valid_svg_in_both_themes(self):
        user = fixture_user()
        for theme in gc.THEMES:
            cards = gc.render_all(user, config(), theme, TODAY)
            self.assertEqual(len(cards), 12)
            for name, svg in cards.items():
                with self.subTest(card=name):
                    root = ET.fromstring(svg)
                    self.assertTrue(root.tag.endswith("svg"))
                    self.assertTrue(name.endswith(f"{theme.suffix}.svg"))
                    self.assertIn(theme.bg, svg)

    def test_every_card_has_title_and_desc(self):
        for name, svg in gc.render_all(fixture_user(), config(), gc.NIGHT, TODAY).items():
            with self.subTest(card=name):
                root = ET.fromstring(svg)
                self.assertEqual(root.get("aria-labelledby"), "card-title card-desc")
                self.assertTrue(root.findtext(f"{SVG_NS}title").strip())
                self.assertTrue(root.findtext(f"{SVG_NS}desc").strip())

    def test_cards_skipped_without_data(self):
        user = fixture_user()
        user["commits"], user["avatarData"] = None, None
        cards = gc.render_all(user, {"toolbox": {"stack": ["Python"]}}, gc.NIGHT, TODAY)
        for skipped in ("clock.svg", "commits.svg", "detect.svg", "fastfetch.svg"):
            self.assertNotIn(skipped, cards)

    def test_commits_card_escapes_and_colors_types(self):
        svg = gc.commits_card(fixture_user(), gc.NIGHT)
        self.assertIn("add &lt;gripper&gt; &amp; suction", svg)
        self.assertIn(f'<tspan dx="8" fill="{gc.NIGHT.green}">feat(arm):</tspan>', svg)
        self.assertNotIn("docs: profile", svg)  # profile repo is left out

    def test_fastfetch_card_fills_placeholders(self):
        cfg = {"fortune": ["hi"], "ascii": ["/\\"], "fields": [["Uptime", "{uptime} · {repos} repos"]]}
        svg = gc.fastfetch_card(fixture_user(), cfg, gc.DAY, TODAY)
        self.assertIn("1y 2mo · 3 repos", svg)
        self.assertNotIn("{uptime}", svg)

    def test_user_text_is_escaped(self):
        svg = gc.profile_card(fixture_user(), gc.NIGHT)
        self.assertIn("Octo &lt;Cat&gt; &amp; Co", svg)
        self.assertIn("builds robots that see", svg)

    def test_projects_card_shows_description_line(self):
        svg = gc.projects_card(fixture_user(), gc.NIGHT)
        self.assertIn("# Dobot control with YOLO", svg)

    def test_activity_card_skipped_when_events_unavailable(self):
        user = fixture_user()
        user["events"] = None
        cards = gc.render_all(user, {"toolbox": {"stack": ["Python"]}}, gc.NIGHT, TODAY)
        self.assertNotIn("activity.svg", cards)


if __name__ == "__main__":
    unittest.main()
