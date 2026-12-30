"""Tests for M2 football Poisson goals model, player ablation, and leakage gates."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from courtpitch import goals
from courtpitch.goals import (
    OUTCOMES,
    PLAYER_STATUSES,
    VARIANTS,
    GoalsModelError,
    M2Fixture,
    PlayerAppearance,
    PlayerProfile,
    PlayerStatusReport,
    PoissonGoalsModel,
    TailMassError,
    TemporalLeakageError,
    brier_multiclass,
    evaluate_walk_forward_ablation,
    load_m2_dataset,
    predict_player_ablation,
    run_negative_controls,
    score_grid_1x2,
    score_matrix,
)

ROOT = Path(__file__).resolve().parent.parent
DATASET_PATH = ROOT / "data" / "synthetic_m2_football.json"
CLI_PATH = ROOT / "run_m2_ablation.py"
UTC = timezone.utc


def _dt(day: int, hour: int = 15, minute: int = 0) -> datetime:
    base = datetime(2025, 8, 1, hour, minute, tzinfo=UTC)
    return base + timedelta(days=day - 1)


def _sample_history() -> list[M2Fixture]:
    rows = [
        ("F1", 1, "Alpha", "Beta", 3, 0),
        ("F2", 1, "Gamma", "Delta", 1, 1),
        ("F3", 8, "Alpha", "Gamma", 2, 0),
        ("F4", 8, "Beta", "Delta", 1, 2),
        ("F5", 15, "Delta", "Alpha", 0, 2),
        ("F6", 15, "Gamma", "Beta", 2, 1),
        ("F7", 22, "Beta", "Alpha", 0, 3),
        ("F8", 22, "Delta", "Gamma", 2, 1),
    ]
    return [
        M2Fixture(
            fixture_id=fid,
            kickoff=_dt(day, 15),
            home=home,
            away=away,
            home_goals=hg,
            away_goals=ag,
            observed_at=_dt(day, 17, 15),
        )
        for fid, day, home, away, hg, ag in rows
    ]


def _sample_squad_and_logs(history: list[M2Fixture]) -> tuple[list[PlayerProfile], list[PlayerAppearance]]:
    profiles = [
        PlayerProfile("alpha_gk1", "Alpha", "goalkeeper"),
        PlayerProfile("alpha_def1", "Alpha", "defender"),
        PlayerProfile("alpha_mid1", "Alpha", "midfielder"),
        PlayerProfile("alpha_att_star", "Alpha", "attacker"),
        PlayerProfile("alpha_att_star2", "Alpha", "attacker"),
        PlayerProfile("alpha_att_sub1", "Alpha", "attacker"),
        PlayerProfile("alpha_att_sub2", "Alpha", "attacker"),
        PlayerProfile("beta_gk1", "Beta", "goalkeeper"),
        PlayerProfile("beta_def1", "Beta", "defender"),
        PlayerProfile("beta_mid1", "Beta", "midfielder"),
        PlayerProfile("beta_att1", "Beta", "attacker"),
        PlayerProfile("beta_att_sub", "Beta", "attacker"),
    ]
    appearances: list[PlayerAppearance] = []
    for fix in history:
        if "Alpha" in (fix.home, fix.away):
            alpha_goals = fix.home_goals if fix.home == "Alpha" else fix.away_goals
            appearances.extend(
                [
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "alpha_gk1", "Alpha", "goalkeeper", 90, True, 0, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "alpha_def1", "Alpha", "defender", 90, True, 0, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "alpha_mid1", "Alpha", "midfielder", 85, True, 0, 1),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "alpha_att_star", "Alpha", "attacker", 90, True, max(alpha_goals - 1, 1), 1),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "alpha_att_star2", "Alpha", "attacker", 80, True, 1, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "alpha_att_sub1", "Alpha", "attacker", 15, False, 0, 0),
                ]
            )
        if "Beta" in (fix.home, fix.away):
            appearances.extend(
                [
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "beta_gk1", "Beta", "goalkeeper", 90, True, 0, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "beta_def1", "Beta", "defender", 90, True, 0, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "beta_mid1", "Beta", "midfielder", 85, True, 0, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "beta_att1", "Beta", "attacker", 85, True, 0, 0),
                    PlayerAppearance(fix.fixture_id, fix.kickoff, fix.observed_at, "beta_att_sub", "Beta", "attacker", 10, False, 0, 0),
                ]
            )
    return profiles, appearances


class PoissonGoalsModelTest(unittest.TestCase):
    def test_empty_history_uses_positive_league_prior(self) -> None:
        model = PoissonGoalsModel(prior_goals_per_team=1.35, prior_home_adv=0.20, ridge=1.0).fit([])
        lam_h, lam_a = model.expected_goals("Promoted United", "Newborough FC")
        self.assertGreater(lam_h, lam_a)
        self.assertAlmostEqual(lam_a, 1.35, places=6)
        self.assertAlmostEqual(lam_h, 1.35 * math.exp(0.20), places=6)

    def test_promoted_team_reverts_to_league_prior_not_zero_strength(self) -> None:
        history = _sample_history()
        model = PoissonGoalsModel(ridge=1.0).fit(history)

        promoted_info = model.team_strength("Promoted United")
        self.assertTrue(promoted_info.reverted_to_prior)
        self.assertEqual(promoted_info.seen_matches, 0)
        self.assertAlmostEqual(promoted_info.log_attack, 0.0, places=9)
        self.assertAlmostEqual(promoted_info.log_defence, 0.0, places=9)
        self.assertAlmostEqual(promoted_info.attack_multiplier, 1.0, places=9)
        self.assertAlmostEqual(promoted_info.defence_multiplier, 1.0, places=9)

        lam_h, lam_a = model.expected_goals("Promoted United", "Alpha")
        self.assertGreater(lam_h, 0.2)
        self.assertGreater(lam_a, 0.2)

    def test_fitted_strengths_rank_dominant_team_above_weak_team(self) -> None:
        history = _sample_history()
        model = PoissonGoalsModel(ridge=0.8).fit(history)
        alpha = model.team_strength("Alpha")
        beta = model.team_strength("Beta")
        self.assertFalse(alpha.reverted_to_prior)
        self.assertGreater(alpha.log_attack, beta.log_attack)
        self.assertGreater(alpha.log_defence, beta.log_defence)

        grid = model.predict_1x2("Alpha", "Beta")
        self.assertGreater(grid.probs["H"], grid.probs["A"])


class ScoreGridTailMassTest(unittest.TestCase):
    def test_score_grid_matches_explicit_region_sums_and_reports_tail_mass(self) -> None:
        lam_h, lam_a = 1.6, 1.1
        max_goals = 16
        matrix = score_matrix(lam_h, lam_a, max_goals=max_goals)
        raw_h = sum(matrix[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1) if i > j)
        raw_d = sum(matrix[i][i] for i in range(max_goals + 1))
        raw_a = sum(matrix[i][j] for i in range(max_goals + 1) for j in range(max_goals + 1) if i < j)
        grid_mass = raw_h + raw_d + raw_a

        res = score_grid_1x2(lam_h, lam_a, max_goals=max_goals, max_tail_mass=1e-5)
        self.assertFalse(res.abstained)
        self.assertIsNotNone(res.probs)
        assert res.probs is not None
        self.assertAlmostEqual(sum(res.probs.values()), 1.0, places=12)
        self.assertAlmostEqual(res.grid_mass, grid_mass, places=12)
        self.assertAlmostEqual(res.tail_mass, max(0.0, 1.0 - grid_mass), places=12)
        self.assertLessEqual(res.tail_mass, 1e-5)
        self.assertAlmostEqual(res.probs["H"], raw_h / grid_mass, places=12)
        self.assertAlmostEqual(res.probs["D"], raw_d / grid_mass, places=12)
        self.assertAlmostEqual(res.probs["A"], raw_a / grid_mass, places=12)

    def test_excessive_tail_mass_raises_and_never_silently_drops_tail(self) -> None:
        with self.assertRaises(TailMassError) as ctx:
            score_grid_1x2(5.5, 4.5, max_goals=6, max_tail_mass=1e-4, on_tail_exceeded="raise")
        self.assertGreater(ctx.exception.tail_mass, 1e-4)
        self.assertEqual(ctx.exception.max_tail_mass, 1e-4)

    def test_excessive_tail_mass_can_explicitly_abstain_with_recorded_tail(self) -> None:
        res = score_grid_1x2(5.5, 4.5, max_goals=6, max_tail_mass=1e-4, on_tail_exceeded="abstain")
        self.assertTrue(res.abstained)
        self.assertIsNone(res.probs)
        self.assertEqual(res.abstain_reason, "tail_mass_exceeded")
        self.assertGreater(res.tail_mass, 1e-4)


class PlayerAblationScenarioTest(unittest.TestCase):
    def setUp(self) -> None:
        self.history = _sample_history()
        self.profiles, self.appearances = _sample_squad_and_logs(self.history)
        self.target = M2Fixture(
            fixture_id="F9",
            kickoff=_dt(29, 15),
            home="Alpha",
            away="Beta",
            home_goals=1,
            away_goals=0,
            observed_at=_dt(29, 17, 15),
        )
        self.cutoff = self.target.kickoff - timedelta(hours=24)
        self.team_model = PoissonGoalsModel(ridge=0.8).fit(self.history)

    def _report(self, player_id: str, team: str, role: str, status: str) -> PlayerStatusReport:
        pub = self.cutoff - timedelta(hours=2)
        seen = self.cutoff - timedelta(hours=1)
        return PlayerStatusReport(
            fixture_id=self.target.fixture_id,
            player_id=player_id,
            team=team,
            role=role,
            status=status,
            published_at=pub,
            first_seen_at=seen,
        )

    def test_unknown_status_is_distinct_from_confirmed_out_and_available(self) -> None:
        self.assertEqual(set(PLAYER_STATUSES), {"available", "uncertain", "confirmed_out", "unknown"})

        pred_avail = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=self.profiles,
            appearances=self.appearances,
            status_reports=[self._report("alpha_att_star", "Alpha", "attacker", "available")],
            mode="synthetic",
        )
        pred_unknown = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=self.profiles,
            appearances=self.appearances,
            status_reports=[self._report("alpha_att_star", "Alpha", "attacker", "unknown")],
            mode="synthetic",
        )
        pred_uncertain = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=self.profiles,
            appearances=self.appearances,
            status_reports=[self._report("alpha_att_star", "Alpha", "attacker", "uncertain")],
            mode="synthetic",
        )
        pred_out = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=self.profiles,
            appearances=self.appearances,
            status_reports=[self._report("alpha_att_star", "Alpha", "attacker", "confirmed_out")],
            mode="synthetic",
        )

        p_play_avail = pred_avail.player_summaries["alpha_att_star"].chance_of_playing
        p_play_unknown = pred_unknown.player_summaries["alpha_att_star"].chance_of_playing
        p_play_uncertain = pred_uncertain.player_summaries["alpha_att_star"].chance_of_playing
        p_play_out = pred_out.player_summaries["alpha_att_star"].chance_of_playing

        self.assertEqual(p_play_out, 0.0)
        self.assertGreater(p_play_unknown, 0.0)
        self.assertNotEqual(p_play_unknown, p_play_out)
        self.assertLess(p_play_out, p_play_uncertain)
        self.assertLess(p_play_uncertain, p_play_unknown)
        self.assertLess(p_play_unknown, p_play_avail)

        assert pred_avail.probs is not None
        assert pred_unknown.probs is not None
        assert pred_out.probs is not None
        self.assertGreater(pred_avail.probs["H"], pred_unknown.probs["H"])
        self.assertGreater(pred_unknown.probs["H"], pred_out.probs["H"])

    def test_mutually_exclusive_scenarios_sum_to_one_and_match_marginal_sum(self) -> None:
        reports = [
            self._report("alpha_att_star", "Alpha", "attacker", "uncertain"),
            self._report("beta_def1", "Beta", "defender", "uncertain"),
        ]
        # Mark other starters available so exactly 2 uncertain starters generate 4 scenarios
        for prof in self.profiles:
            if prof.player_id not in {"alpha_att_star", "beta_def1"}:
                reports.append(self._report(prof.player_id, prof.team, prof.role, "available"))

        pred = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=self.profiles,
            appearances=self.appearances,
            status_reports=reports,
            mode="synthetic",
        )
        self.assertEqual(len(pred.scenarios), 4)
        self.assertAlmostEqual(sum(s.weight for s in pred.scenarios), 1.0, places=12)

        assert pred.probs is not None
        for outcome in OUTCOMES:
            expected = sum(s.weight * s.probs[outcome] for s in pred.scenarios)
            self.assertAlmostEqual(pred.probs[outcome], expected, places=12)

    def test_two_absent_starters_do_not_double_allocate_same_replacement(self) -> None:
        reports = [
            self._report("alpha_att_star", "Alpha", "attacker", "confirmed_out"),
            self._report("alpha_att_star2", "Alpha", "attacker", "confirmed_out"),
        ]
        for prof in self.profiles:
            if prof.player_id not in {"alpha_att_star", "alpha_att_star2"}:
                reports.append(self._report(prof.player_id, prof.team, prof.role, "available"))

        pred = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=self.profiles,
            appearances=self.appearances,
            status_reports=reports,
            mode="synthetic",
        )
        r1 = pred.player_summaries["alpha_att_star"].replacement_id
        r2 = pred.player_summaries["alpha_att_star2"].replacement_id
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertNotEqual(r1, r2)

    def test_new_player_without_history_reverts_to_role_prior(self) -> None:
        profiles = list(self.profiles) + [PlayerProfile("beta_new_signing", "Beta", "attacker")]
        reports = [self._report("beta_new_signing", "Beta", "attacker", "available")]
        pred = predict_player_ablation(
            fixture=self.target,
            cutoff=self.cutoff,
            team_model=self.team_model,
            profiles=profiles,
            appearances=self.appearances,
            status_reports=reports,
            mode="synthetic",
        )
        new_summary = pred.player_summaries["beta_new_signing"]
        self.assertTrue(new_summary.reverted_to_role_prior)
        self.assertAlmostEqual(new_summary.attack_impact_per90, 0.0, places=9)
        assert pred.probs is not None
        self.assertAlmostEqual(sum(pred.probs.values()), 1.0, places=9)


class TemporalLeakageNegativeControlTest(unittest.TestCase):
    def setUp(self) -> None:
        self.history = _sample_history()
        self.profiles, self.appearances = _sample_squad_and_logs(self.history)
        self.target = M2Fixture(
            fixture_id="F9",
            kickoff=_dt(29, 15),
            home="Alpha",
            away="Beta",
            home_goals=2,
            away_goals=0,
            observed_at=_dt(29, 17, 15),
        )
        self.cutoff = self.target.kickoff - timedelta(hours=24)
        self.team_model = PoissonGoalsModel(ridge=0.8).fit(self.history)

    def test_rejects_post_match_actual_minutes_feature(self) -> None:
        leaked_report = PlayerStatusReport(
            fixture_id="F9",
            player_id="alpha_att_star",
            team="Alpha",
            role="attacker",
            status="available",
            published_at=self.cutoff - timedelta(hours=3),
            first_seen_at=self.cutoff - timedelta(hours=2),
            actual_minutes=90,
        )
        with self.assertRaises(TemporalLeakageError):
            predict_player_ablation(
                fixture=self.target,
                cutoff=self.cutoff,
                team_model=self.team_model,
                profiles=self.profiles,
                appearances=self.appearances,
                status_reports=[leaked_report],
                mode="synthetic",
            )

    def test_rejects_target_match_appearance_in_history(self) -> None:
        leaked_appearance = PlayerAppearance(
            fixture_id="F9",
            kickoff=self.target.kickoff,
            observed_at=self.target.observed_at,
            player_id="alpha_att_star",
            team="Alpha",
            role="attacker",
            minutes=90,
            starter=True,
            goals=2,
            assists=0,
        )
        with self.assertRaises(TemporalLeakageError):
            predict_player_ablation(
                fixture=self.target,
                cutoff=self.cutoff,
                team_model=self.team_model,
                profiles=self.profiles,
                appearances=self.appearances + [leaked_appearance],
                status_reports=[],
                mode="synthetic",
            )

    def test_rejects_starting_xi_published_after_cutoff(self) -> None:
        late_xi = PlayerStatusReport(
            fixture_id="F9",
            player_id="alpha_att_star",
            team="Alpha",
            role="attacker",
            status="confirmed_out",
            published_at=self.target.kickoff - timedelta(hours=1),
            first_seen_at=self.target.kickoff - timedelta(minutes=55),
            source_id="official-starting-xi",
        )
        with self.assertRaises(TemporalLeakageError):
            predict_player_ablation(
                fixture=self.target,
                cutoff=self.cutoff,
                team_model=self.team_model,
                profiles=self.profiles,
                appearances=self.appearances,
                status_reports=[late_xi],
                mode="synthetic",
            )

    def test_rejects_status_first_seen_after_cutoff(self) -> None:
        late_seen = PlayerStatusReport(
            fixture_id="F9",
            player_id="alpha_att_star",
            team="Alpha",
            role="attacker",
            status="confirmed_out",
            published_at=self.cutoff - timedelta(hours=2),
            first_seen_at=self.cutoff + timedelta(minutes=10),
        )
        with self.assertRaises(TemporalLeakageError):
            predict_player_ablation(
                fixture=self.target,
                cutoff=self.cutoff,
                team_model=self.team_model,
                profiles=self.profiles,
                appearances=self.appearances,
                status_reports=[late_seen],
                mode="synthetic",
            )

    def test_rejects_unverified_timestamp_in_live_mode(self) -> None:
        unverified_live = PlayerStatusReport(
            fixture_id="F9",
            player_id="alpha_att_star",
            team="Alpha",
            role="attacker",
            status="confirmed_out",
            published_at=None,
            first_seen_at=self.cutoff - timedelta(hours=1),
            timestamp_verified=False,
        )
        with self.assertRaises(TemporalLeakageError):
            predict_player_ablation(
                fixture=self.target,
                cutoff=self.cutoff,
                team_model=self.team_model,
                profiles=self.profiles,
                appearances=self.appearances,
                status_reports=[unverified_live],
                mode="live",
            )


class WalkForwardAblationAndCliTest(unittest.TestCase):
    def test_multiclass_brier_is_not_divided_by_class_count(self) -> None:
        probs = {"H": 0.6, "D": 0.3, "A": 0.1}
        # (0.6 - 1)^2 + (0.3 - 0)^2 + (0.1 - 0)^2 = 0.16 + 0.09 + 0.01 = 0.26
        self.assertAlmostEqual(brier_multiclass(probs, "H"), 0.26, places=12)

    def test_walk_forward_ablation_on_synthetic_cohort_and_negative_controls(self) -> None:
        dataset = load_m2_dataset(DATASET_PATH)
        self.assertTrue(dataset.synthetic)
        self.assertEqual(dataset.mode, "synthetic")

        report = evaluate_walk_forward_ablation(dataset, horizon_hours=24.0, seed=20261206)
        self.assertEqual(tuple(report.variants.keys()), VARIANTS)

        n_total = len(dataset.fixtures)
        self.assertGreaterEqual(n_total, 30)
        for name, summary in report.variants.items():
            self.assertEqual(summary.total_fixtures, n_total, msg=name)
            self.assertEqual(summary.predicted_fixtures, n_total, msg=name)
            self.assertAlmostEqual(summary.coverage, 1.0, places=9)
            self.assertGreater(summary.log_loss, 0.0)
            self.assertGreater(summary.brier, 0.0)
            # Empty reliability bins must be None, never coerced to 0.0
            for outcome in OUTCOMES:
                for bin_row in summary.reliability[outcome]:
                    if bin_row["count"] == 0:
                        self.assertIsNone(bin_row["empirical_rate"])

        self.assertEqual(len(report.paired_comparisons), 3)
        for pair in report.paired_comparisons:
            self.assertEqual(pair.overlap_count, n_total)
            self.assertEqual(pair.total_cohort_count, n_total)
            self.assertEqual(len(pair.bootstrap_ci_95_log_loss_diff), 2)
            self.assertLessEqual(
                pair.bootstrap_ci_95_log_loss_diff[0],
                pair.bootstrap_ci_95_log_loss_diff[1],
            )

        controls = run_negative_controls(dataset, horizon_hours=24.0)
        self.assertEqual(len(controls), 5)
        self.assertTrue(all(item["rejected"] and item["error_type"] == "TemporalLeakageError" for item in controls))

    def test_a_baseline_that_cannot_predict_stops_the_run(self) -> None:
        # Five rejections prove nothing if clean input is rejected too.
        dataset = load_m2_dataset(DATASET_PATH)
        with mock.patch.object(
            goals,
            "predict_player_ablation",
            side_effect=TemporalLeakageError("clean input rejected"),
        ):
            with self.assertRaisesRegex(
                GoalsModelError, "negative-control baseline does not predict"
            ):
                run_negative_controls(dataset, horizon_hours=24.0)

    def test_mutating_final_fixture_result_leaves_earlier_predictions_unchanged(self) -> None:
        dataset = load_m2_dataset(DATASET_PATH)
        report_a = evaluate_walk_forward_ablation(dataset, horizon_hours=24.0, seed=7)

        mutated_fixtures = list(dataset.fixtures)
        last = mutated_fixtures[-1]
        mutated_fixtures[-1] = M2Fixture(
            fixture_id=last.fixture_id,
            kickoff=last.kickoff,
            home=last.home,
            away=last.away,
            home_goals=0,
            away_goals=5,
            observed_at=last.observed_at,
        )
        mutated_dataset = dataset.with_fixtures(mutated_fixtures)
        report_b = evaluate_walk_forward_ablation(mutated_dataset, horizon_hours=24.0, seed=7)

        for variant in VARIANTS:
            preds_a = report_a.variants[variant].predictions[:-1]
            preds_b = report_b.variants[variant].predictions[:-1]
            self.assertEqual(len(preds_a), len(preds_b))
            for pa, pb in zip(preds_a, preds_b):
                self.assertEqual(pa.fixture_id, pb.fixture_id)
                self.assertEqual(pa.probs, pb.probs)

    def test_abstention_lowers_coverage_and_shrinks_paired_overlap_honestly(self) -> None:
        dataset = load_m2_dataset(DATASET_PATH)
        # Setting an ultra-small max_goals=1 with strict tail threshold forces Poisson variants to abstain
        report = evaluate_walk_forward_ablation(
            dataset,
            horizon_hours=24.0,
            max_goals=1,
            max_tail_mass=1e-4,
            on_tail_exceeded="abstain",
            seed=7,
        )
        self.assertAlmostEqual(report.variants["baseline"].coverage, 1.0, places=9)
        self.assertLess(report.variants["goals_team_only"].coverage, 1.0)
        pair = next(
            p for p in report.paired_comparisons
            if p.challenger == "goals_team_only" and p.reference == "baseline"
        )
        self.assertEqual(pair.overlap_count, report.variants["goals_team_only"].predicted_fixtures)
        self.assertEqual(pair.total_cohort_count, len(dataset.fixtures))

    def test_cli_text_and_json_outputs_are_deterministic_and_em_dash_free(self) -> None:
        proc_text = subprocess.run(
            [sys.executable, str(CLI_PATH)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertNotIn("\u2014", proc_text.stdout)
        self.assertIn("goals_player_ablation", proc_text.stdout)
        self.assertIn("TemporalLeakageError", proc_text.stdout)

        proc_json_1 = subprocess.run(
            [sys.executable, str(CLI_PATH), "--json"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        proc_json_2 = subprocess.run(
            [sys.executable, str(CLI_PATH), "--json"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc_json_1.stdout, proc_json_2.stdout)
        self.assertNotIn("\u2014", proc_json_1.stdout)
        payload = json.loads(proc_json_1.stdout)
        self.assertTrue(payload["synthetic"])
        self.assertTrue(payload["negative_controls_all_rejected"])
        self.assertEqual(
            list(payload["variants"].keys()),
            ["baseline", "goals_team_only", "goals_player_ablation"],
        )


if __name__ == "__main__":
    unittest.main()
