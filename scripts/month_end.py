"""Daily checks recover overdue month-end work; successful publication deduplicates it."""
import argparse
import calendar
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHANGHAI = timezone(timedelta(hours=8))


def is_month_end(value):
    return (value.date() + timedelta(days=1)).month != value.month


def as_shanghai(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('A timezone-aware timestamp is required')
    return value.astimezone(SHANGHAI)


def due_at(month):
    if not isinstance(month, str) or not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month):
        raise ValueError('Month must be YYYY-MM')
    year, number = map(int, month.split('-'))
    return datetime(year, number, calendar.monthrange(year, number)[1], 23, tzinfo=SHANGHAI)


def due_month(now):
    local = as_shanghai(now)
    month = local.strftime('%Y-%m')
    if local < due_at(month):
        month = (local.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')
    return month


def completed_month(state_path):
    if not state_path.exists():
        return None
    state = json.loads(state_path.read_text(encoding='utf-8'))
    if not isinstance(state, dict) or 'completedMonth' not in state:
        raise ValueError('Invalid month-end completion state')
    month = state['completedMonth']
    due_at(month)  # Invalid state must fail visibly, never silently skip collection.
    return month


def should_collect(event, now, completed):
    month = due_month(now)
    if completed is not None and due_at(completed) > as_shanghai(now):
        raise ValueError('Completion state points to a future deadline')
    return event != 'schedule' or completed is None or completed < month


def mark_complete(state_path, check_path, month, now):
    """Called only after collection, validation and Pages deployment have succeeded."""
    now = as_shanghai(now)
    deadline = due_at(month)
    if month > due_month(now):
        raise ValueError('Cannot complete a month before its deadline')
    previous = completed_month(state_path)
    if previous is not None and previous >= month:
        return False  # Re-runs must neither duplicate nor move the marker backwards.
    check = json.loads(check_path.read_text(encoding='utf-8'))
    checked = as_shanghai(datetime.fromisoformat(check['checkedAt'].replace('Z', '+00:00')))
    if not deadline <= checked <= now:
        raise ValueError('Successful collection must be at or after the target deadline and not in the future')
    state = {
        'completedMonth': month,
        'completedAt': now.isoformat(timespec='seconds'),
        'checkedAt': checked.isoformat(timespec='seconds'),
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(state_path)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--complete', metavar='YYYY-MM')
    args = parser.parse_args(argv)
    # Use execution time: GitHub can delay creating the scheduled event itself.
    now = datetime.now(SHANGHAI)
    state_path = ROOT / 'data/month-end-state.json'
    if args.complete:
        changed = mark_complete(state_path, ROOT / 'data/last-check.json', args.complete, now)
        print(f'Month-end {args.complete}; completion state updated={changed}')
        return
    month = due_month(now)
    completed = completed_month(state_path)
    run = should_collect(os.getenv('GITHUB_EVENT_NAME'), now, completed)
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as file:
        file.write(f'run={str(run).lower()}\nmonth={month}\n')
    print(f'Shanghai execution time {now.isoformat()}; due={month}; completed={completed}; collect={run}')


if __name__ == '__main__':
    main()
