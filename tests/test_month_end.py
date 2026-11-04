"""Offline regressions for month-end deadlines, catch-up and successful-run deduplication."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import month_end


def moment(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


class MonthEndTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / 'data').mkdir()
        self.state = self.root / 'data/month-end-state.json'
        self.check = self.root / 'data/last-check.json'

    def write_check(self, checked_at):
        self.check.write_text(json.dumps({'checkedAt': checked_at}), encoding='utf-8')

    def complete(self, month='2026-10', checked='2026-11-01T02:54:00+08:00',
                 now='2026-11-01T03:00:00+08:00'):
        self.write_check(checked)
        return month_end.mark_complete(self.state, self.check, month, moment(now))

    def test_deadline_boundaries_month_lengths_and_year_rollover(self):
        cases = [
            ('2026-10-31T22:59:59+08:00', '2026-09'),
            ('2026-10-31T23:00:00+08:00', '2026-10'),
            ('2026-10-31T15:00:00Z', '2026-10'),
            ('2026-04-30T22:59:59+08:00', '2026-03'),
            ('2026-04-30T23:00:00+08:00', '2026-04'),
            ('2024-02-28T23:00:00+08:00', '2024-01'),
            ('2024-02-29T22:59:59+08:00', '2024-01'),
            ('2024-02-29T23:00:00+08:00', '2024-02'),
            ('2024-03-01T02:00:00+08:00', '2024-02'),
            ('2025-02-28T23:00:00+08:00', '2025-02'),
            ('2025-03-01T02:00:00+08:00', '2025-02'),
            ('2026-12-31T23:00:00+08:00', '2026-12'),
            ('2027-01-01T02:00:00+08:00', '2026-12'),
        ]
        for timestamp, expected in cases:
            with self.subTest(timestamp=timestamp):
                self.assertEqual(month_end.due_month(moment(timestamp)), expected)

    def test_reported_delayed_event_created_after_midnight_is_not_skipped(self):
        now = moment('2026-10-31T18:53:52Z')
        self.assertEqual(month_end.due_month(now), '2026-10')
        self.assertTrue(month_end.should_collect('schedule', now, '2026-09'))

    def test_delay_past_the_next_utc_day_still_catches_up(self):
        now = moment('2026-11-02T10:00:00Z')
        self.assertEqual(month_end.due_month(now), '2026-10')
        self.assertTrue(month_end.should_collect('schedule', now, '2026-09'))

    def test_normal_month_end_collects_once_due(self):
        self.assertTrue(month_end.should_collect('schedule', moment('2026-10-31T23:00:00+08:00'), '2026-09'))
        self.assertFalse(month_end.should_collect('schedule', moment('2026-10-31T22:59:59+08:00'), '2026-09'))

    def test_non_month_end_skips_when_previous_deadline_is_complete(self):
        for day in (1, 4, 15, 28, 30):
            with self.subTest(day=day):
                self.assertFalse(month_end.should_collect('schedule', moment(f'2026-10-{day:02d}T23:00:00+08:00'), '2026-09'))

    def test_missing_marker_bootstraps_on_a_non_month_end_day(self):
        now = moment('2026-11-04T23:00:00+08:00')
        self.assertIsNone(month_end.completed_month(self.state))
        self.assertTrue(month_end.should_collect('schedule', now, month_end.completed_month(self.state)))
        self.assertEqual(month_end.due_month(now), '2026-10')

    def test_successful_publication_skips_queued_runs_and_later_daily_checks(self):
        self.assertTrue(self.complete())
        completed = month_end.completed_month(self.state)
        for timestamp in ('2026-11-01T03:01:00+08:00', '2026-11-04T23:00:00+08:00',
                          '2026-11-30T22:59:59+08:00'):
            with self.subTest(timestamp=timestamp):
                self.assertFalse(month_end.should_collect('schedule', moment(timestamp), completed))
        self.assertTrue(month_end.should_collect('schedule', moment('2026-11-30T23:00:00+08:00'), completed))

    def test_successful_collection_without_publication_does_not_suppress_retry(self):
        self.write_check('2026-11-01T02:54:00+08:00')
        self.assertTrue(month_end.should_collect('schedule', moment('2026-11-02T23:00:00+08:00'), month_end.completed_month(self.state)))

    def test_manual_and_push_runs_can_refresh_a_completed_month(self):
        self.complete()
        for event in ('workflow_dispatch', 'push'):
            with self.subTest(event=event):
                self.assertTrue(month_end.should_collect(event, moment('2026-11-04T23:00:00+08:00'), '2026-10'))

    def test_completion_records_the_logical_month_and_successful_check(self):
        self.assertTrue(self.complete())
        state = json.loads(self.state.read_text(encoding='utf-8'))
        self.assertEqual(state, {
            'completedMonth': '2026-10',
            'completedAt': '2026-11-01T03:00:00+08:00',
            'checkedAt': '2026-11-01T02:54:00+08:00',
        })
        self.assertFalse(self.state.with_suffix('.tmp').exists())

    def test_early_october_report_cannot_count_as_month_end_completion(self):
        # The real October report was archived at 03:46, before the 23:00 deadline.
        with self.assertRaises(ValueError):
            self.complete(checked='2026-10-31T03:46:42+08:00')
        self.assertFalse(self.state.exists())

    def test_completion_accepts_a_check_exactly_at_deadline(self):
        self.assertTrue(self.complete(checked='2026-10-31T15:00:00Z'))

    def test_future_or_naive_check_cannot_mark_completion(self):
        for checked in ('2026-11-01T03:00:01+08:00', '2026-11-01T02:54:00'):
            with self.subTest(checked=checked), self.assertRaises(ValueError):
                self.complete(checked=checked)
            self.assertFalse(self.state.exists())

    def test_cannot_complete_a_month_before_its_deadline(self):
        with self.assertRaises(ValueError):
            self.complete(month='2026-11')
        self.assertFalse(self.state.exists())

    def test_missing_or_broken_check_leaves_the_month_pending(self):
        with self.assertRaises(FileNotFoundError):
            month_end.mark_complete(self.state, self.check, '2026-10', moment('2026-11-01T03:00:00+08:00'))
        self.check.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            month_end.mark_complete(self.state, self.check, '2026-10', moment('2026-11-01T03:00:00+08:00'))
        self.assertFalse(self.state.exists())

    def test_completion_is_idempotent_and_never_moves_backwards(self):
        self.complete()
        original = self.state.read_bytes()
        self.assertFalse(self.complete(now='2026-11-02T03:00:00+08:00'))
        self.assertFalse(self.complete(month='2026-09'))
        self.assertEqual(self.state.read_bytes(), original)

    def test_failed_state_write_keeps_previous_completion_for_retry(self):
        self.complete()
        self.write_check('2026-12-01T01:00:00+08:00')
        with patch.object(Path, 'replace', side_effect=OSError('disk failure')), self.assertRaises(OSError):
            month_end.mark_complete(self.state, self.check, '2026-11', moment('2026-12-01T02:00:00+08:00'))
        completed = month_end.completed_month(self.state)
        self.assertEqual(completed, '2026-10')
        self.assertTrue(month_end.should_collect('schedule', moment('2026-12-02T23:00:00+08:00'), completed))

    def test_invalid_completion_state_fails_visibly(self):
        for content in ('{broken', '[]', '{}', '{"completedMonth": null}',
                        '{"completedMonth": "2026-1"}', '{"completedMonth": "2026-13"}'):
            with self.subTest(content=content):
                self.state.write_text(content, encoding='utf-8')
                with self.assertRaises(ValueError):
                    month_end.completed_month(self.state)

    def test_naive_execution_time_is_rejected(self):
        with self.assertRaises(ValueError):
            month_end.due_month(moment('2026-11-01T02:53:52'))

    def test_future_completion_state_cannot_silently_disable_collection(self):
        with self.assertRaises(ValueError):
            month_end.should_collect('schedule', moment('2026-11-04T23:00:00+08:00'), '2026-11')

    def test_gate_uses_execution_time_even_if_creation_time_is_stale(self):
        output = self.root / 'github-output'
        with patch.object(month_end, 'ROOT', self.root), patch.object(month_end, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = moment('2026-11-04T23:00:00+08:00')
            with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_OUTPUT': str(output),
                                         'RUN_CREATED_AT': '2026-10-01T15:00:00Z'}):
                month_end.main([])
        self.assertEqual(output.read_text(encoding='utf-8'), 'run=true\nmonth=2026-10\n')
        self.assertFalse(self.state.exists())  # The gate itself must never claim success.

    def test_completion_command_then_gate_skips_the_same_month(self):
        output = self.root / 'github-output'
        self.write_check('2026-11-01T02:54:00+08:00')
        with patch.object(month_end, 'ROOT', self.root), patch.object(month_end, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = moment('2026-11-01T03:00:00+08:00')
            month_end.main(['--complete', '2026-10'])
            with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_OUTPUT': str(output)}):
                month_end.main([])
        self.assertEqual(output.read_text(encoding='utf-8'), 'run=false\nmonth=2026-10\n')


if __name__ == '__main__':
    unittest.main()
