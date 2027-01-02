import unittest
from unittest.mock import patch
from datetime import date
from courtpitch import scout


class LiveTests(unittest.TestCase):
    def test_alias(self):
        for name in ('Manchester United FC', 'Man Utd'):
            for alias in ('MU', 'Man United', 'Manchester United'):
                self.assertEqual(scout.resolve(alias, [name, 'Manchester City']), name)

    def test_fpl(self):
        teams = [{'id': 1, 'name': 'Man Utd'}, {'id': 2, 'name': 'Brighton'}]
        match = dict(team_h=1, team_a=2, finished=True, team_h_score=0,
                     team_a_score=2, kickoff_time='2026-09-09T12:00:00Z')
        rows = scout.fpl_rows(teams, [match, dict(match, finished=False,
                             kickoff_time='2027-02-01T12:00:00Z')], '2026')
        self.assertEqual(scout.split(rows, date(2027, 1, 2)),
                         ([('2026-09-09','Man Utd','Brighton',0,2)],
                          [('2027-02-01','Man Utd','Brighton')], 0))
        with self.assertRaises(ValueError):
            scout.fpl_rows(teams, [match], '2025')

    def test_fallback(self):
        with patch.object(scout, 'fpl', side_effect=TimeoutError), patch.object(
            scout, '_fetch', return_value=['fallback']):
            self.assertEqual(scout.load('en','2026'), ['fallback'])

    def test_stale(self):
        rows = [dict(team1='Man Utd', team2='Brighton', date='2026-08-10', score=[1,0])]
        with patch.object(scout,'load',return_value=rows), patch.object(scout,'date',wraps=date) as clock:
            clock.today.return_value = date(2027,1,2)
            page = scout.page('league=en&season=2026&q=MU&vs=Brighton&lab=1')[1]
            self.assertIn('Simulation paused', page)
            self.assertNotIn('class="heat"', page)
    def test_lab(self):
        rows = [dict(team1='Man Utd', team2='Brighton', date=f'2025-09-{d:02}', score=[2,1])
                for d in range(1, 11)]
        rows.append(dict(team1='East',team2='West',date='2025-08-01'))
        with patch.object(scout,'load',return_value=rows):
            query = 'league=en&season=2025&q=MU&vs=Brighton&lab=1'
            page = scout.page(query)[1]
            self.assertIn('Historical', page)
            self.assertIn('class="heat"', page)
            rows[-1]['team1'] = 'Man Utd'
            self.assertIn('Simulation paused', scout.page(query)[1])
