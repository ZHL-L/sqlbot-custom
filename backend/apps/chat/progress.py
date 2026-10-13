"""Public query stages and timings derived from existing execution logs."""
import json


STAGES = {
    'prepare': {'CHOOSE_DATASOURCE', 'CHOOSE_TABLE', 'FILTER_TERMS',
                'FILTER_SQL_EXAMPLE', 'FILTER_CUSTOM_PROMPT', 'EXTRACT_KEYWORDS'},
    'sql': {'GENERATE_SQL', 'GENERATE_SQL_WITH_PERMISSIONS', 'GENERATE_DYNAMIC_SQL'},
    'query': {'EXECUTE_SQL'},
    'chart': {'GENERATE_CHART', 'GENERATE_PICTURE'},
}


def progress_event(stage):
    if stage not in STAGES:
        raise ValueError('Unknown query stage')
    return 'data:' + json.dumps({'type': 'progress', 'stage': stage}) + '\n\n'


def stage_durations(logs):
    """Merge overlapping logged intervals; omit absent/unfinished operations.

    These are recorded operation times, not a partition of request wall time.
    Recommendations, analysis and prediction have independent lifecycles.
    """
    intervals = {stage: [] for stage in STAGES}
    for log in logs:
        operation = getattr(log.operate, 'name', log.operate)
        start, end = log.start_time, log.finish_time
        if start is None or end is None or end < start:
            continue
        for stage, operations in STAGES.items():
            if operation in operations:
                intervals[stage].append((start, end))
                break
    result = {}
    for stage, spans in intervals.items():
        if not spans:
            continue
        spans.sort()
        left, right = spans[0]
        seconds = 0.0
        for start, end in spans[1:]:
            if start <= right:
                right = max(right, end)
            else:
                seconds += (right - left).total_seconds()
                left, right = start, end
        result[stage] = round(seconds + (right - left).total_seconds(), 2)
    return result
