"""Optional online league explorer. Independent of the forecast ledger."""
import json
import os
import time
from functools import lru_cache
import unicodedata
from datetime import date
from html import escape
from http.client import HTTPException
from urllib.parse import parse_qs, urlencode
from urllib.request import urlopen

LEAGUES = {"en": "Premier League", "es": "La Liga", "de": "Bundesliga",
           "it": "Serie A", "fr": "Ligue 1"}
SEASONS = {str(y): f"{y}-{str(y+1)[2:]}" for y in range(2026, 2021, -1)}
BASE = "https://raw.githubusercontent.com/openfootball/football.json/master/"


def enabled():
    return os.getenv("COURTPITCH_SCOUT") == "1"


def load(league, season):
    window = int(time.monotonic() // 900)
    if league == 'en' and season == '2026':
        try:
            return fpl(season, window)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
            pass
    return _fetch(league, season, window)


def fpl_rows(teams, fixtures, season):
    names = {team['id']: team['name'] for team in teams}
    rows = []
    for game in fixtures:
        kickoff = game['kickoff_time']
        if not kickoff:
            continue
        day = date.fromisoformat(kickoff[:10])
        if not date(int(season), 7, 1) <= day < date(int(season)+1, 7, 1):
            raise ValueError('season mismatch')
        row: dict = dict(team1=names[game['team_h']], team2=names[game['team_a']],
                   date=day.isoformat(), provider='FPL')
        if game['finished'] is True:
            row['score'] = [game['team_h_score'], game['team_a_score']]
        rows.append(row)
    return rows


@lru_cache(maxsize=1)
def fpl(season, window):
    def get(path):
        with urlopen('https://fantasy.premierleague.com/api/' + path, timeout=12) as res:
            return json.loads(res.read(4_000_000))

    teams = get('bootstrap-static/')['teams']
    fixtures = get('fixtures/')
    if len(teams) != 20 or len(fixtures) != 380:
        raise ValueError('incomplete feed')
    rows = fpl_rows(teams, fixtures, season)
    if not rows:
        raise ValueError('no fixtures')
    # Validate dates, team names and scores before caching the feed.
    split(rows, date.today())
    return rows


@lru_cache(maxsize=6)
def _fetch(league, season, window):
    with urlopen(f"{BASE}{SEASONS[season]}/{league}.1.json", timeout=6) as response:
        rows = json.loads(response.read(524289))["matches"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty feed")
    return rows


def key(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if c.isalnum())


def resolve(text, teams):
    if not key(text):
        return None
    if key(text) in {'mu', 'mufc', 'manunited', 'manutd', 'manchesterunited', 'manchesterunitedfc'}:
        return next((t for t in teams if key(t) in {'manutd', 'manchesterunited', 'manchesterunitedfc'}), None)
    matches = [t for t in teams if key(text) in key(t)]
    exact = [t for t in matches if key(t) == key(text)]
    return (exact or matches)[0] if exact or len(matches) == 1 else None


def split(rows, today):
    results, upcoming, missing = [], [], 0
    for row in rows:
        day = row["date"]
        when = date.fromisoformat(day)
        home, away = row["team1"], row["team2"]
        if not all(isinstance(t, str) and t for t in (home, away)):
            raise ValueError("invalid team")
        score = row.get("score")
        if isinstance(score, dict):
            score = score.get("ft")
        if score is None:
            if when >= today:
                upcoming.append((day, home, away))
            else:
                missing += 1
        elif len(score) == 2 and all(type(g) is int and g >= 0 for g in score):
            if when <= today:
                results.append((day, home, away, *score))
        else:
            raise ValueError("invalid score")
    return sorted(results, reverse=True), sorted(upcoming), missing


def games(rows):
    return ''.join(
        f'<li><time>{day}</time><span>{escape(h)} <b>{a} : {b}</b> {escape(v)}</span></li>'
        for day, h, v, a, b in rows
    ) or '<li>No results available.</li>'


def profile(team, results, upcoming):
    from courtpitch.clubstats import render
    rows = [r for r in results if team in r[1:3]]
    scores = [(a,b) if h == team else (b,a) for _,h,_,a,b in rows]
    form = ['W' if a > b else 'L' if a < b else 'D' for a,b in scores]
    badges = ''.join(f'<span class="form-{x}">{x}</span>' for x in form[:5])
    fixtures = [r for r in upcoming if team in r[1:]]
    schedule = ''.join(f'<li><time>{d}</time>{escape(h)} vs {escape(v)}</li>'
                       for d,h,v in fixtures[:3]) or '<li>No further dates listed.</li>'
    return (
        f'<article class="match"><div class="tag">Season · {len(rows)} played</div>'
        f'<h3>{escape(team)}</h3><strong>{form.count("W")}W {form.count("D")}D {form.count("L")}L</strong>'
        f' · Goals for {sum(a for a,b in scores)} · Against {sum(b for a,b in scores)}'
        f'<h4>Last five · newest first</h4><div class="form-row">{badges}</div>'
        f'<ul class="scores">{games(rows[:5])}</ul><h4>Next fixtures</h4>'
        f'<ul class="scores">{schedule}</ul>{render(team, results)}</article>'
    )


def select(name, options, value):
    choices = ''.join(f'<option value="{k}"{" selected" if k == value else ""}>{v}</option>'
                      for k,v in options.items())
    return f'<label>{name.title()}<select name="{name}">{choices}</select></label>'


def page(query):
    params = parse_qs(query)
    league = params.get('league', ['en'])[0]
    season = params.get('season', ['2026'])[0]
    q, vs = [params.get(k, [''])[0].strip() for k in ('q', 'vs')]
    if league not in LEAGUES or season not in SEASONS or max(len(q), len(vs)) > 100:
        return 400, '<a href="/teams">Reset invalid search</a>'
    body = (
        '<header class="hero"><span class="mode">Football / Online</span><h1>Team scout</h1>'
        '<p>Explore a league or compare two clubs. Results are not live.</p></header>'
        '<form class="scout" action="/teams" method="get">'
        + select('league', LEAGUES, league) + select('season', SEASONS, season)
        + f'<label>Team<input list="clubs" name="q" placeholder="All clubs" value="{escape(q)}"></label>'
        f'<label>Compare with<input list="clubs" name="vs" placeholder="Optional" value="{escape(vs)}"></label>'
        '<button>Explore</button></form>'
    )
    if not query:
        return 200, body + '<p>Select Explore to load clubs, or try <a href="/teams?league=en&amp;q=Arsenal&amp;vs=Chelsea">Arsenal vs Chelsea</a>.</p>'
    try:
        source = load(league, season)
        results, upcoming, missing = split(source, date.today())
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return 503, body + '<p class="notice">Season unavailable. Retry or choose another season.</p>'
    teams = sorted({r[k] for r in source for k in ("team1", "team2")})
    body += '<datalist id="clubs">' + ''.join(f'<option value="{escape(t)}"></option>' for t in teams) + '</datalist>'
    latest = results[0][0] if results else 'none'
    credit = (f'<a href="{BASE}{SEASONS[season]}/{league}.1.json">OpenFootball</a>')
    if source[0].get('provider') == 'FPL':
        credit = '<a href="https://fantasy.premierleague.com/fixtures">Fantasy Premier League</a>'
    body += (f'<p class="meta">{credit} · {len(results)} results · Latest score: {latest}'
             ' · Separate from the demo ledger</p>')
    if missing:
        body += f'<p class="notice">Incomplete season data: {missing} past fixtures without final scores. Stats use reported results only.</p>'
    first, second = resolve(q, teams), resolve(vs, teams)
    if first and (not vs or second) and first != second:
        if second:
            historical = date.today() >= date(int(season)+1, 7, 1)
            stale = not results or (not historical and (date.today()-date.fromisoformat(latest)).days > 14)
            affected = any(r['date'] < str(date.today()) and
                           (not r.get('score') or isinstance(r['score'], dict) and not r['score'].get('ft')) and
                           {r['team1'], r['team2']} & {first, second} for r in source)
            if stale or affected or missing > 2:
                body += '<p class="notice">Simulation paused: scores are missing or over 14 days old. Choose a complete season.</p>'
            else:
                from courtpitch.matchlab import panel
                body += panel(results, first, second, league, season, historical, params.get('lab') == ['1'])
        body += '<div class="grid">' + profile(first, results, upcoming)
        if second:
            body += profile(second, results, upcoming)
        body += '</div>'
        if second:
            meetings = [r for r in results if set(r[1:3]) == {first, second}]
            body += f'<h2>Head to head · {SEASONS[season]}</h2><ul class="scores">{games(meetings)}</ul>'
    else:
        body += '<h2>Choose a club</h2>'
        if q or vs:
            body += '<p>Choose distinct clubs from this league and season. Use full names for ambiguous searches.</p>'
        body += '<div class="clubs">'
        for team in teams:
            values = dict(league=league, season=season, q=first or team)
            if first and first != team:
                values['vs'] = team
            body += f'<a href="/teams?{escape(urlencode(values))}">{escape(team)}</a>'
        body += '</div>'
    return 200, body
