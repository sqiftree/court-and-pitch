"""Checks for the Team scout home/away season breakdown."""

import unittest

from courtpitch.clubstats import render


RESULTS = [
    ("2025-10-12", "Alpha", "Beta", 3, 0),
    ("2025-10-11", "Gamma", "Alpha", 1, 1),
    ("2025-10-10", "Delta", "Alpha", 2, 0),
    ("2025-10-09", "Alpha", "Epsilon", 2, 1),
    ("2025-10-08", "Alpha", "Zeta", 0, 0),
    ("2025-10-07", "Eta", "Alpha", 0, 2),
    ("2025-10-06", "Alpha", "Theta", 1, 2),
    ("2025-10-05", "Iota", "Alpha", 3, 0),
    ("2025-10-04", "Other", "Other Two", 5, 5),
    ("2025-10-03", "Kappa", "Alpha", 0, 4),
    ("2025-10-02", "Alpha", "Lambda", 1, 0),
    ("2025-10-01", "Mu", "Alpha", 2, 2),
    ("2025-09-30", "Alpha", "Nu", 0, 1),
]


class ClubStatsTest(unittest.TestCase):
    def test_renders_collapsible_breakdown(self):
        html = render("Alpha", RESULTS)
        self.assertTrue(html.startswith("<details"))
        self.assertIn("<summary>Season breakdown: Alpha</summary>", html)
        self.assertIn("<h4>Home</h4>", html)
        self.assertIn("<h4>Away</h4>", html)
        self.assertIn("</details>", html)
        self.assertNotIn("\n", html)
        self.assertNotIn("\u2014", html)
        self.assertNotIn("<style", html)
        self.assertNotIn("style=", html)

    def test_home_and_away_stats_are_split(self):
        html = render("Alpha", RESULTS)
        home = html.split("<h4>Home</h4>")[1].split("</section>")[0]
        away = html.split("<h4>Away</h4>")[1].split("</section>")[0]
        self.assertIn("<b>Played</b> 6", home)
        self.assertIn("<b>W</b> 3", home)
        self.assertIn("<b>D</b> 1", home)
        self.assertIn("<b>L</b> 2", home)
        self.assertIn("<b>Win %</b> 50.0%", home)
        self.assertIn("<b>Goals per game for</b> 1.17", home)
        self.assertIn("<b>Goals per game against</b> 0.67", home)
        self.assertIn("<b>Clean sheets</b> 3", home)
        self.assertIn("<b>Played</b> 6", away)
        self.assertIn("<b>W</b> 2", away)
        self.assertIn("<b>D</b> 2", away)
        self.assertIn("<b>L</b> 2", away)
        self.assertIn("<b>Win %</b> 33.3%", away)
        self.assertIn("<b>Goals per game for</b> 1.50", away)
        self.assertIn("<b>Goals per game against</b> 1.33", away)
        self.assertIn("<b>Clean sheets</b> 2", away)

    def test_last_ten_form_is_overall_and_newest_first(self):
        html = render("Alpha", RESULTS)
        self.assertIn(
            "<b>Last 10 form</b> W D L W D W L L W W", html
        )

    def test_team_name_is_escaped(self):
        html = render('<Alpha & "Co">', RESULTS)
        self.assertIn("<summary>Season breakdown: &lt;Alpha &amp; &quot;Co&quot;&gt;</summary>", html)
        self.assertNotIn("<Alpha", html)

    def test_empty_results_use_zeroes(self):
        html = render("Alpha", [])
        self.assertIn("<b>Played</b> 0", html)
        self.assertIn("<b>Win %</b> 0.0%", html)
        self.assertIn("<b>Goals per game for</b> 0.00", html)
        self.assertIn("<b>Goals per game against</b> 0.00", html)
        self.assertIn("<b>Clean sheets</b> 0", html)
        self.assertIn("<b>Last 10 form</b> None", html)

    def test_other_teams_results_are_ignored(self):
        html = render("Alpha", [("2025-10-04", "Other", "Other Two", 5, 5)])
        self.assertIn("<b>Played</b> 0", html)
        self.assertIn("<b>Last 10 form</b> None", html)

    def test_win_percentage_rounds_to_one_decimal(self):
        rows = [
            ("2025-10-03", "Alpha", "B", 1, 0),
            ("2025-10-02", "Alpha", "C", 2, 1),
            ("2025-10-01", "Alpha", "D", 0, 1),
        ]
        html = render("Alpha", rows)
        self.assertIn("<b>Win %</b> 66.7%", html)


if __name__ == "__main__":
    unittest.main()
