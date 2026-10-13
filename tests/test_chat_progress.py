import json
import sys
import unittest
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from apps.chat.progress import progress_event, stage_durations


def log(operation, start, end):
    base = datetime(2026, 10, 13)
    return SimpleNamespace(operate=operation,
                           start_time=None if start is None else base + timedelta(seconds=start),
                           finish_time=None if end is None else base + timedelta(seconds=end))


class QueryProgressTests(unittest.TestCase):
    def test_database_timing_is_separate_from_model_time(self):
        result = stage_durations([
            log('CHOOSE_TABLE', 0, 2), log('GENERATE_SQL', 2, 20),
            log('GENERATE_SQL_WITH_PERMISSIONS', 20, 21),
            log('EXECUTE_SQL', 22, 22.394), log('GENERATE_CHART', 23, 31),
            log('GENERATE_RECOMMENDED_QUESTIONS', 31, 50),
        ])
        self.assertEqual(result, {'prepare': 2, 'sql': 19, 'query': 0.39, 'chart': 8})

    def test_overlapping_intervals_are_counted_once_and_retries_accumulate(self):
        self.assertEqual(stage_durations([
            log('FILTER_TERMS', 1, 4), log('CHOOSE_TABLE', 2, 3),
            log('FILTER_SQL_EXAMPLE', 3, 5), log('CHOOSE_TABLE', 8, 9),
            log('GENERATE_SQL', 9, 11), log('GENERATE_SQL', 12, 15),
        ]), {'prepare': 5, 'sql': 5})

    def test_missing_unfinished_and_invalid_logs_do_not_invent_zero_duration(self):
        self.assertEqual(stage_durations([
            log('EXECUTE_SQL', 1, None), log('GENERATE_SQL', None, 4),
            log('GENERATE_CHART', 5, 4), log('ANALYSIS', 0, 10),
            log('PREDICT_DATA', 0, 10), log('UNKNOWN', 0, 10),
        ]), {})
        self.assertEqual(stage_durations([log('EXECUTE_SQL', 1, 1)]), {'query': 0})

    def test_enum_operations_and_public_stage_events(self):
        operation = Enum('Operation', {'GENERATE_SQL': '0'})
        self.assertEqual(stage_durations([log(operation.GENERATE_SQL, 0, 2)]), {'sql': 2})
        for stage in ('prepare', 'sql', 'query', 'chart'):
            event = progress_event(stage)
            self.assertTrue(event.endswith('\n\n'))
            self.assertEqual(json.loads(event[5:]), {'type': 'progress', 'stage': stage})
        with self.assertRaises(ValueError):
            progress_event('private stage')


if __name__ == '__main__':
    unittest.main()
