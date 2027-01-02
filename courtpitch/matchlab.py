"""On-demand scenario, never a ledger entry."""
from html import escape
from urllib.parse import urlencode

from courtpitch.labmodel import predict
from courtpitch.labv2 import predict as predict_challenger


def panel(results, home, away, league, season, historical, active):
    def link(a, b):
        query = urlencode(dict(league=league, season=season, q=a, vs=b, lab=1))
        return '/teams?' + escape(query) + '#lab'

    h, a = escape(home), escape(away)
    mode = 'Historical scenario' if historical else 'Season to date'
    start = (f'<section class="lab" id="lab"><span class="mode">Match Lab / {mode}</span>'
             f'<h2>{h} vs {a}</h2><p>Home: {h} · Away: {a} · '
             f'<a href="{link(away,home)}">Swap venues</a></p>')
    if not active:
        return start + f'<a class="runlab" href="{link(home,away)}">Predict match →</a></section>'
    try:
        model = predict(results, home, away)
    except ValueError:
        return start + '<p>Need five home games and five away games at the respective venues.</p></section>'
    odds = ''.join(f'<div>{name}<strong>{value:.1%}</strong></div>'
                   for name, value in zip((h, 'Draw', a), model['probabilities']))
    grid = model['grid']
    peak = max(map(max, grid))
    cells = '<b>H/A</b>' + ''.join(f'<b>{i}</b>' for i in range(6))
    for i, row in enumerate(grid):
        cells += f'<b>{i}</b>'
        for j, prob in enumerate(row):
            cells += (f'<span title="{i}:{j} ({prob:.2%})" '
                      f'style="color:{"#112d27" if prob/peak > 0.38 else "white"};background:rgba(193,252,96,{0.12+0.88*prob/peak:.3f})">{prob:.1%}</span>')
    top = ''.join(f'<li>{i} : {j} <b>{prob:.1%}</b></li>' for i,j,prob in model['scores'])
    baseline = (start + f'<div class="labodds">{odds}</div><div class="labgrid"><div>'
                f'<h3>Model goals · {model["home_goals"]:.2f} : {model["away_goals"]:.2f}</h3>'
                f'<p>Top scores in the grid</p><ol>{top}</ol></div><div>'
                '<h3>Score probabilities</h3><p>Home rows · Away columns · 0 to 5 goals</p>'
                f'<div class="heat">{cells}</div></div></div>'
                '<p>Experimental independent Poisson model. Venue scoring and concession rates are '
                'smoothed toward league averages. Uses reported season results, not lineups or shot xG. '
                'Hypothetical matchup, not a backtest or a calibrated forecast. <a href="/performance">See validation</a></p>')

    try:
        challenger_model = predict_challenger(results, home, away)
    except ValueError as error:
        challenger_html = (
            '<div class="labv12"><h3>Experimental v1.2 challenger</h3>'
            f'<p>Challenger abstained: {escape(str(error))}</p></div>'
        )
    else:
        probabilities = challenger_model['probabilities']
        raw = challenger_model['raw_probabilities']
        elo = challenger_model['elo_probabilities']
        calibration = challenger_model['calibration']
        challenger_odds = ''.join(
            f'<div>{name}<strong>{value:.1%}</strong></div>'
            for name, value in zip((h, 'Draw', a), probabilities)
        )
        factors = ''.join(
            f'<li>{escape(factor)}</li>' for factor in challenger_model['factors']
        )
        calibration_note = (
            f"Calibration applied with temperature {calibration['temperature']:.2f} "
            f"on {calibration['samples']} earlier matches."
            if calibration['applied']
            else f"Calibration abstained: {calibration['reason']}."
        )
        challenger_html = (
            '<div class="labv12"><h3>Experimental v1.2 challenger</h3>'
            f'<div class="labodds">{challenger_odds}</div>'
            f'<p>Elo comparator probabilities: {elo[0]:.1%} / {elo[1]:.1%} / {elo[2]:.1%}</p>'
            f'<p>Raw challenger probabilities before calibration: '
            f'{raw[0]:.1%} / {raw[1]:.1%} / {raw[2]:.1%}</p>'
            f'<p>Model goals · {challenger_model["home_goals"]:.2f} : '
            f'{challenger_model["away_goals"]:.2f}</p>'
            f'<h4>Factors</h4><ul>{factors}</ul>'
            f'<p>{escape(calibration_note)}</p>'
            '<p>Experimental challenger shown next to the original baseline. '
            'It uses recency weighting, opponent strength, a Dixon-Coles correction and '
            'calibration fitted only on earlier data. Not a backtest or a live track record.</p></div>'
        )
    return baseline + challenger_html + '</section>'
