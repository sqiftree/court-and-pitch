"""Walk-forward validation for Match Lab, independent of the demo ledger."""
from math import log
from .labmodel import MIN_FIXTURES, predict


def evaluate(rows):
    losses, reference, hits = [], [], []
    for day, home, away, x, y in sorted(rows):
        past = [r for r in rows if r[0] < day]
        if (sum(r[1] == home for r in past) < MIN_FIXTURES or
                sum(r[2] == away for r in past) < MIN_FIXTURES):
            continue
        p = predict(past, home, away)["probabilities"]
        outcome = (x < y) + (x <= y)
        counts = [1, 1, 1]
        for _, _, _, a, b in past:
            counts[(a < b) + (a <= b)] += 1
        reference.append(-log(counts[outcome] / sum(counts)))
        losses.append(-log(max(p[outcome], 1e-15)))
        hits.append(p.index(max(p)) == outcome)
    n = len(losses)
    if not n:
        raise ValueError("No eligible fixtures")
    return dict(played=n, loss=sum(losses)/n, reference=sum(reference)/n, hits=sum(hits))


if __name__ == "__main__":
    from datetime import date
    from . import scout
    for year in ("2023", "2024", "2025"):
        scores, upcoming, missing = scout.split(scout.load("en", year), date.today())
        if missing or upcoming or len(scores) != 380:
            raise ValueError("Expected a complete Premier League season")
        print(year, evaluate(scores))
