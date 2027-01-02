"""Extra home/away season breakdown for the Team scout page."""

from html import escape


def _stats(team, results, venue):
    played = wins = draws = losses = goals_for = goals_against = clean_sheets = 0
    for _day, home, away, home_goals, away_goals in results:
        if venue == "home":
            if home != team:
                continue
            scored, conceded = home_goals, away_goals
        else:
            if away != team:
                continue
            scored, conceded = away_goals, home_goals
        played += 1
        if scored > conceded:
            wins += 1
        elif scored < conceded:
            losses += 1
        else:
            draws += 1
        goals_for += scored
        goals_against += conceded
        if conceded == 0:
            clean_sheets += 1
    win_pct = (100.0 * wins / played) if played else 0.0
    for_pg = (goals_for / played) if played else 0.0
    against_pg = (goals_against / played) if played else 0.0
    return (
        f"<span><b>Played</b> {played}</span> "
        f"<span><b>W</b> {wins}</span> "
        f"<span><b>D</b> {draws}</span> "
        f"<span><b>L</b> {losses}</span> "
        f"<span><b>Win %</b> {win_pct:.1f}%</span> "
        f"<span><b>Goals per game for</b> {for_pg:.2f}</span> "
        f"<span><b>Goals per game against</b> {against_pg:.2f}</span> "
        f"<span><b>Clean sheets</b> {clean_sheets}</span>"
    )


def _form(team, results):
    badges = []
    for _day, home, away, home_goals, away_goals in results:
        if home == team:
            scored, conceded = home_goals, away_goals
        elif away == team:
            scored, conceded = away_goals, home_goals
        else:
            continue
        if scored > conceded:
            badges.append("W")
        elif scored < conceded:
            badges.append("L")
        else:
            badges.append("D")
        if len(badges) == 10:
            break
    return " ".join(badges) if badges else "None"


def render(team, results):
    """Return compact, escaped HTML for a team's home and away season stats."""
    rows = list(results)
    title = escape(str(team))
    return (
        f"<details><summary>Season breakdown: {title}</summary>"
        f"<section><h4>Home</h4><p>{_stats(team, rows, 'home')}</p></section>"
        f"<section><h4>Away</h4><p>{_stats(team, rows, 'away')}</p></section>"
        f"<p><b>Last 10 form</b> {_form(team, rows)}</p>"
        f"</details>"
    )
