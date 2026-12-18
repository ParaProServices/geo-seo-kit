import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from parapro_aeo_langgraph import graph
from parapro_aeo_langgraph.cli import digest, markdown
from parapro_aeo_langgraph.state import initial_state, prior_week, read_baseline

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "run_config.json"
ACTIONS = [
    "send_email",
    "draft_email",
    "submit_form",
    "modify_dns",
    "publish",
    "create_pr",
    "write_to_service",
    "unknown_action",
]


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.page = self.config["pages"][0]

    def compare(self, **changes):
        state = initial_state(self.config | changes)
        before = deepcopy(state)
        actual = graph.run_audit(state)
        self.assertEqual(actual, graph.LocalStateRunner().invoke(state))
        self.assertEqual(state, before)
        return actual

    def test_full_analysis(self):
        other = dict(
            self.page,
            url=self.page["url"] + "other",
            title=" ",
            claims={"pickup": "never"},
        )
        result = self.compare(pages=[other, self.page])
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["target_urls"], [self.page["url"], other["url"]])
        self.assertEqual(result["lint_findings"], [other["url"] + " missing title"])
        self.assertEqual(result["claim_conflicts"], ["pickup"])
        self.assertEqual(
            result["accuracy_findings"], [other["url"] + " mismatch pickup"]
        )
        self.assertEqual(result["freshness_diff"], {})
        self.assertEqual(result["sov_summary"]["basis_points"], 4000)
        self.assertEqual(result["regressions"], [])
        self.assertEqual(result["budget_steps_used"], 5)
        self.assertNotIn(self.page["text"], json.dumps(digest(result)))

    def test_missing_evidence_is_explicit(self):
        result = self.compare(
            pages=[{"url": self.page["url"]}], mentions=0, total_mentions=0
        )
        self.assertEqual(len(result["lint_findings"]), 3)
        self.assertEqual(
            result["accuracy_findings"], [self.page["url"] + " missing pickup"]
        )
        self.assertIsNone(result["sov_summary"]["basis_points"])
        self.assertIn("No sample.", markdown(result))

    def test_step_limits(self):
        for n in range(5):
            with self.subTest(limit=n):
                result = self.compare(max_steps=n)
                self.assertEqual(result["status"], "BUDGET_EXHAUSTED")
                self.assertEqual(result["budget_steps_used"], n)
                self.assertEqual(bool(result["fingerprints"]), n > 0)
                self.assertIsNone(result["sov_summary"]["basis_points"])
                self.assertIn("Not evaluated.", markdown(result))

    def test_cost_limits_and_exact_boundary(self):
        for cap, steps in [(0, 0), (5, 2), (9, 4), (10, 5)]:
            with self.subTest(cap=cap):
                result = self.compare(step_cost_micros=2, max_cost_micros=cap)
                self.assertEqual(result["budget_steps_used"], steps)
                self.assertEqual(result["cost_micros_used"], steps * 2)
                self.assertEqual(result["budget_exhausted"], steps < 5)

    def test_gate_is_deny_by_default(self):
        with patch(
            "socket.socket.connect", side_effect=AssertionError("unexpected network")
        ) as connect:
            for action in ACTIONS:
                with self.subTest(action=action):
                    result = self.compare(proposed_actions=[action])
                    self.assertEqual(result["status"], "AWAITING_HUMAN_APPROVAL")
                    self.assertEqual(result["pending_approvals"], [action])
            connect.assert_not_called()

    def test_budget_cannot_bypass_gate(self):
        result = self.compare(max_steps=0, proposed_actions=ACTIONS)
        self.assertTrue(result["budget_exhausted"])
        self.assertEqual(result["budget_steps_used"], 0)
        self.assertEqual(result["pending_approvals"], ACTIONS)
        self.assertEqual(result["status"], "AWAITING_HUMAN_APPROVAL")

    def test_markdown_treats_actions_as_data(self):
        action = "![external](https://legacy-retired-example.invalid/)"
        report = markdown(self.compare(proposed_actions=[action]))
        self.assertIn("\n    " + action + "\n", report)

    def test_validation_rejects_unsafe_or_ambiguous_configuration(self):
        for changes in [
            {"max_steps": -1},
            {"max_steps": True},
            {"max_steps": 3.2},
            {"max_cost_micros": "1"},
            {"step_cost_micros": -1},
            {"proposed_actions": "email"},
            {"proposed_actions": [""]},
            {"approved": True},
            {"week": "2026-W54"},
            {"week": "../x"},
            {"pages": []},
            {"pages": [self.page, self.page]},
            {"mentions": 11},
            {"pages": [{"url": "file:///page"}]},
            {"pages": [{"url": "https://user@[::1]/"}]},
            {"pages": [dict(self.page, claims={"x": False})]},
            {"run_id": "line\nline"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                initial_state(self.config | changes)

    def test_exact_preceding_week_across_year(self):
        self.assertEqual(prior_week("2021-W01"), "2020-W53")
        self.assertEqual(prior_week("2026-W01"), "2025-W52")

    def test_comparison_tracks_all_url_categories_and_new_issues(self):
        url = self.page["url"]
        same = dict(self.page, url=url + "same", title="")
        removed = dict(self.page, url=url + "removed")
        prior = self.compare(pages=[self.page, same, removed])
        new = dict(self.page, url=url + "new")
        changed = dict(self.page, description="", claims={"pickup": "Sunday"})
        current = initial_state(
            self.config | dict(week="2026-W51", pages=[new, same, changed], mentions=2)
        )
        current["previous"] = read_baseline(digest(prior), "catalog", "2026-W50")
        result = graph.run_audit(current)
        self.assertEqual(result, graph.LocalStateRunner().invoke(current))
        self.assertEqual(
            result["freshness_diff"],
            dict(
                added=[new["url"]],
                removed=[removed["url"]],
                changed=[url],
                unchanged=[same["url"]],
            ),
        )
        self.assertEqual(
            result["regressions"],
            [
                "Page removed: " + removed["url"],
                "Lint: " + url + " missing description",
                "Conflict: pickup",
                "Accuracy: " + url + " mismatch pickup",
                "Share of voice declined",
            ],
        )

    def test_invalid_history_fails_closed(self):
        baseline = digest(self.compare())
        invalid_fields: list[dict[str, object]] = [
            dict(monitor_id="other"),
            dict(week="2026-W49"),
            dict(schema_version=2),
            dict(budget_exhausted=True),
            dict(fingerprints={}),
            dict(target_urls=[]),
            dict(target_urls=[self.page["url"], self.page["url"] + "extra"]),
            dict(budget_steps_used=4),
            dict(cost_micros_used=999),
            dict(pending_approvals=["publish"]),
            dict(sov_summary={}),
            dict(sov_summary={"mentions": 4, "total_mentions": 10, "basis_points": 4000.0}),
            dict(accuracy_findings="bad"),
        ]
        for bad in invalid_fields:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                read_baseline(baseline | bad, "catalog", "2026-W50")

    def test_invalid_url_port_rejected(self):
        for bad_url in (
            "https://example.invalid:99999/page",
            "https://example.invalid:abc/page",
            "https://example.invalid:0/page",
        ):
            with self.subTest(url=bad_url), self.assertRaises(ValueError):
                initial_state(self.config | {"pages": [dict(self.page, url=bad_url)]})

    def test_local_runner_accepts_optional_config_arg(self):
        state = initial_state(self.config)
        cfg = {"configurable": {"thread_id": state["run_id"]}}
        runner = graph.LocalStateRunner()
        self.assertEqual(runner.invoke(state, cfg), runner.invoke(state))

    def test_fallback_builder(self):
        with patch.object(graph, "HAS_LANGGRAPH", False):
            self.assertIsInstance(graph.build_graph(), graph.LocalStateRunner)
            with self.assertRaises(RuntimeError):
                graph.build_graph(checkpointer=object())
            self.compare(proposed_actions=ACTIONS)

    @unittest.skipUnless(graph.HAS_LANGGRAPH, "langgraph extra not installed")
    def test_offline_entry_disables_inherited_tracing(self):
        from langsmith import tracing_context
        from langsmith.utils import tracing_is_enabled

        build = graph.build_graph

        def check_context():
            self.assertFalse(tracing_is_enabled())
            return build()

        with (
            tracing_context(enabled=True),
            patch.object(
                graph, "build_graph", side_effect=check_context
            ) as factory,
            patch(
                "socket.socket.connect", side_effect=AssertionError("network")
            ) as connect,
        ):
            self.compare()
            factory.assert_called_once()
            connect.assert_not_called()

    @unittest.skipUnless(graph.HAS_LANGGRAPH, "langgraph extra not installed")
    def test_native_interrupt_survives_graph_rebuild_and_resume_has_no_effect(self):
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.types import Command
        from langsmith import tracing_context

        for limit in (0, 5):
            with (
                self.subTest(limit=limit),
                tracing_context(enabled=False),
                patch("socket.socket.connect") as connect,
            ):
                saver = InMemorySaver()
                app = graph.build_graph(checkpointer=saver)
                state = initial_state(
                    self.config | dict(proposed_actions=ACTIONS, max_steps=limit)
                )
                config = {"configurable": {"thread_id": state["run_id"]}}
                result = app.invoke(state, config)
                self.assertEqual(
                    result["__interrupt__"][0].value["actions"], ACTIONS
                )
                rebuilt = graph.build_graph(checkpointer=saver)
                checkpoint = rebuilt.get_state(config)
                self.assertEqual(checkpoint.next, ("outbound_action_gate",))
                self.assertEqual(
                    checkpoint.values, graph.LocalStateRunner().invoke(state)
                )
                after = rebuilt.invoke(Command(resume=True), config)
                self.assertEqual(after, checkpoint.values)
                self.assertEqual(rebuilt.get_state(config).next, ())
                connect.assert_not_called()

    @unittest.skipIf(graph.HAS_LANGGRAPH, "langgraph extra is installed")
    def test_actual_dependency_free_environment(self):
        self.assertIsInstance(graph.build_graph(), graph.LocalStateRunner)
        self.assertEqual(self.compare()["status"], "COMPLETED")
