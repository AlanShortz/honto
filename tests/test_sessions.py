"""Claude Code adapter + the session diagnostics: continuity, supervision, context (session part)."""
import os
import unittest
from datetime import timedelta

from honto import diagnostics as dx
from honto.adapters import claude_code as cc
from honto.records import API_ERROR, CUT_OFF, ENDED, LIMIT, USER_ABORT
from tests.helpers import CLAUDE_ROOT, NEVER, NOW, assert_mutation_kills

A = os.path.join(CLAUDE_ROOT, "-work-repo-a", "s-a.jsonl")   # limits, API errors, cut-offs, asks, announcements
B = os.path.join(CLAUDE_ROOT, "-work-repo-b", "s-b.jsonl")   # clean: normal turns, no "proceed"
START = NOW - timedelta(days=30)


def parse(path, repo):
    s, stops = cc.parse_session(path, now=NOW)
    s.repo = repo
    for x in stops:
        x.repo = repo
    return s, stops


class AdapterTest(unittest.TestCase):
    def test_turn_stops_are_classified_from_the_log(self):
        s, stops = parse(A, "a")
        self.assertEqual([x.kind for x in stops], [LIMIT, ENDED, CUT_OFF, API_ERROR, ENDED, USER_ABORT, CUT_OFF])
        self.assertEqual(stops[0].gap_min, 15)                       # limit at 10:05, "Please proceed" at 10:20
        self.assertIsNone(stops[-1].next_ts)                         # the final cut-off was never resumed
        self.assertTrue(stops[1].last_text.endswith("Want me to open the PR?"))
        self.assertEqual(stops[3].next_text, "continue")

    def test_session_tokens_ignore_sidechains_and_synthetic_messages(self):
        s, _ = parse(A, "a")
        self.assertEqual((s.first_ctx, s.peak_ctx, s.compactions, s.human_messages), (180005, 191005, 1, 7))

    def test_wrapper_system_instruction_is_not_human_text(self):
        e = {"type": "user", "message": {"content": "<system_instruction>x</system_instruction>\n\nFix it"}}
        self.assertEqual(cc.human_text(e), "Fix it")
        self.assertIsNone(cc.human_text({"type": "user", "message": {"content": "<task-notification>done"}}))

    def test_clean_session_has_no_interruptions(self):
        _, stops = parse(B, "b")
        self.assertEqual([x.kind for x in stops], [ENDED, ENDED])


class ContinuityTest(unittest.TestCase):
    def check_positive(self):
        _, stops = parse(A, "a")
        sec = dx.continuity(stops, START, NOW)
        self.assertEqual(len(sec.findings), 1)
        self.assertIn("1 usage limit, 1 API error, 2 cut off mid-turn", sec.findings[0].evidence[0])
        self.assertIn("1 never resumed", sec.findings[0].evidence[1])

    def test_positive(self):
        self.check_positive()

    def test_negative_control(self):
        _, stops = parse(B, "b")
        sec = dx.continuity(stops, START, NOW)
        self.assertEqual(sec.findings, [])
        self.assertIn("No turn was stopped", "\n".join(sec.body))

    def test_mutation_interruptions_ignored(self):
        assert_mutation_kills(self, self.check_positive, ("honto.diagnostics.INTERRUPTIONS", ()))

    def test_mutation_errors_misread_as_normal_ends(self):
        assert_mutation_kills(self, self.check_positive,
                              ("honto.adapters.claude_code.error_kind", lambda e: (ENDED, "")))


class SupervisionTest(unittest.TestCase):
    def check_positive(self):
        _, stops = parse(A, "a")
        sec = dx.supervision(stops, START, NOW)
        self.assertEqual(len(sec.findings), 1)
        self.assertIn("1 after a question or offer, 1 after an announcement", sec.findings[0].evidence[0])
        self.assertIn("3 of 5 proceed messages (60%) followed interruptions", sec.findings[0].evidence[1])

    def test_positive(self):
        self.check_positive()

    def test_negative_control_clean_session(self):
        _, stops = parse(B, "b")
        self.assertEqual(dx.supervision(stops, START, NOW).findings, [])

    def test_negative_control_proceed_after_interruptions_only(self):
        _, stops = parse(A, "a")
        only_interrupted = [x for x in stops if x.kind != ENDED]
        self.assertEqual(dx.supervision(only_interrupted, START, NOW).findings, [])

    def test_proceed_detection(self):
        for t in ["Please proceed", "Yes please proceed", "continue", "Ok go ahead", "Go."]:
            self.assertTrue(dx.is_proceed(t), t)
        for t in ["Looks good, ship it to staging next week", "Why did you continue?", "Actually, use staging"]:
            self.assertFalse(dx.is_proceed(t), t)

    def test_mutation_ending_classifier_broken(self):
        assert_mutation_kills(self, self.check_positive,
                              ("honto.diagnostics.ASK", NEVER), ("honto.diagnostics.ANNOUNCE", NEVER))

    def test_mutation_proceed_detector_broken(self):
        assert_mutation_kills(self, self.check_positive, ("honto.diagnostics.is_proceed", lambda t: False))


class ContextSessionsTest(unittest.TestCase):
    def check_positive(self):
        a, _ = parse(A, "a")
        b, _ = parse(B, "b")
        sec = dx.context([a, b], [])
        self.assertEqual([f.title for f in sec.findings], ["a: sessions start with 180k tokens of context"])
        self.assertEqual(sec.findings[0].severity, "high")

    def test_positive(self):
        self.check_positive()

    def test_negative_control(self):
        b, _ = parse(B, "b")
        self.assertEqual(dx.context([b], []).findings, [])

    def test_mutation_usage_not_read(self):
        assert_mutation_kills(self, self.check_positive, ("honto.adapters.claude_code.ctx_tokens", lambda u: 0))


if __name__ == "__main__":
    unittest.main()
