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

    def test_pick_projects_prefers_pins_and_skips_profile_repo(self):
        user = fixture_user()
        self.assertEqual([r["name"] for r in gc.pick_projects(user)], ["robot-arm", "dotfiles"])
        user["pinnedItems"]["nodes"] = [{}, user["repositories"]["nodes"][2]]
        self.assertEqual([r["name"] for r in gc.pick_projects(user)], ["dotfiles"])


class CommitTests(unittest.TestCase):
    def test_busiest_repos_and_load_average(self):
        commits = fixture_user()["commits"]
        self.assertEqual(gc.busiest_repos(commits, "octo", TODAY), [("robot-arm", 2), ("dotfiles", 1)])
        self.assertEqual(gc.busiest_repos(commits, "octo", TODAY, days=3), [("robot-arm", 1)])
        one, week, month = gc.load_average(commits, TODAY)
        self.assertEqual(one, 1.0)  # Dec 3 01:30 local
        self.assertAlmostEqual(week, 4 / 7)
        self.assertAlmostEqual(month, 4 / 30)

    def test_now_training_skips_profile_repo_and_marks_active_days(self):
        status = gc.now_training(fixture_user()["commits"], "octo", TODAY)
        self.assertEqual(status["repo"], "robot-arm")
        # robot-arm commits: Dec 3 01:30 and Nov 30 23:10 local; window is Nov 27..Dec 3.
        self.assertEqual(status["days"], [False, False, False, True, False, False, True])
        self.assertIsNone(gc.now_training([commit("octo", "2026-12-01T00:00:00", "x")], "octo", TODAY))

    def test_magician_ik_round_trips_through_fk(self):
        for reach, height in ((165, -30), (200, -110), (260, 40)):
            x, z = gc.magician_fk(*gc.magician_ik(reach, height))
            self.assertAlmostEqual(x, reach, places=6)
            self.assertAlmostEqual(z, height, places=6)

    def test_magician_ik_rejects_poses_the_real_arm_cannot_reach(self):
        for reach, height in ((330, 0), (70, -60), (300, 120)):
            self.assertIsNone(gc.magician_ik(reach, height))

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
            self.assertEqual(len(cards), 4)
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
        cards = gc.render_all(user, {}, gc.NIGHT, TODAY)
        for skipped in ("projects.svg", "hero.svg", "roadmap.svg"):
            self.assertNotIn(skipped, cards)

    def test_heatmap_card_includes_totals_row(self):
        svg = gc.heatmap_card(fixture_user(), gc.NIGHT, TODAY)
        root = ET.fromstring(svg)
        labels = [el.text for el in root.iter(f"{SVG_NS}text") if el.get("class") == "fl"]
        self.assertEqual(labels, ["all-time contribs", "current streak", "longest streak", "commits (1y)", "pull requests", "stars"])
        self.assertIn("commits (1y): 42", root.findtext(f"{SVG_NS}desc"))

    def test_heatmap_arm_picks_only_reachable_days(self):
        svg = gc.heatmap_card(fixture_user(), gc.NIGHT, TODAY)
        self.assertIn("Dobot Magician", svg)
        for k in range(4):
            self.assertIn(f'class="src{k}"', svg)
            self.assertIn(f'class="c{k}"', svg)

    def test_hero_card_without_avatar_or_config_extras(self):
        user = fixture_user()
        user["avatarData"] = None
        svg = gc.hero_card(user, {"detections": [{"label": "face", "conf": 0.9, "box": [0, 0, 1, 1]}]}, gc.DAY, TODAY)
        root = ET.fromstring(svg)
        self.assertNotIn("face 0.90", svg)  # no boxes over a placeholder
        self.assertIn("uptime 1y 2mo", svg)
        self.assertIn("Languages: Python 67%, PowerShell 33%.", root.findtext(f"{SVG_NS}desc"))

    def test_hero_card_escapes_and_shows_now_training(self):
        cfg = {"name": "Octo <Cat> & Co", "role": "R&D <arms>", "fields": [["stack", "a · b"]], "links": ["x.dev"],
               "detections": [{"label": "hand", "conf": 0.91, "box": [0.1, 0.5, 0.3, 0.3]}]}
        svg = gc.hero_card(fixture_user(), cfg, gc.NIGHT, TODAY)
        ET.fromstring(svg)
        self.assertIn("Octo &lt;Cat&gt; &amp; Co", svg)
        self.assertIn("R&amp;D &lt;arms&gt;", svg)
        self.assertIn("hand 0.91", svg)
        self.assertIn("robot-arm", svg)  # now training: newest non-profile repo


    def test_htop_card_ranks_busy_repos_first(self):
        svg = gc.htop_card(fixture_user(), gc.NIGHT, TODAY)
        ET.fromstring(svg)
        self.assertLess(svg.index(">robot-arm<"), svg.index(">dotfiles<"))
        self.assertIn("Dobot control with YOLO", svg)
        self.assertNotIn(">octo<", svg)

    def test_pacman_card_clamps_progress_and_escapes(self):
        roadmap = {"packages": [{"name": "a<b", "desc": "x & y", "progress": 140}], "note": "soon"}
        svg = gc.pacman_card(roadmap, gc.DAY, TODAY)
        ET.fromstring(svg)
        self.assertIn("a&lt;b-<tspan", svg)
        self.assertIn("100%", svg)
        self.assertIn("warning:", svg)


if __name__ == "__main__":
    unittest.main()
