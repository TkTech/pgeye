import { useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { addUtcMonths, DAY, startOfUtcDay, startOfUtcMonth, type Span } from '@/lib/timeSelection';

const monthLabel = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' });
const dayLabel = new Intl.DateTimeFormat(undefined, { dateStyle: 'full', timeZone: 'UTC' });
const weekdayLabel = new Intl.DateTimeFormat(undefined, { weekday: 'short', timeZone: 'UTC' });
const WEEKDAYS = Array.from({ length: 7 }, (_, i) => weekdayLabel.format(Date.UTC(2024, 0, 1 + i)));

const touches = (day: number, span: Span) => day < span.to && day + DAY > span.from;

interface Props {
  month: number;
  onMonthChange: (month: number) => void;
  selected: Span;
  compared: Span | null;
  anchor: number | null;
  min: number;
  max: number;
  onPick: (day: number) => void;
}

export function RangeCalendar({ month, onMonthChange, selected, compared, anchor, min, max, onPick }: Props) {
  const { t } = useTranslation();
  const grid = useRef<HTMLDivElement>(null);
  const moveFocus = useRef(false);
  const [focusDay, setFocusDay] = useState(() => startOfUtcDay(selected.from));
  const [hoverDay, setHoverDay] = useState<number | null>(null);

  const firstDay = startOfUtcDay(min);
  const lastDay = startOfUtcDay(max);
  const days: number[] = [];
  for (let day = month; day < addUtcMonths(month, 1); day += DAY) days.push(day);
  const leading = (new Date(month).getUTCDay() + 6) % 7;
  const enabled = (day: number) => day >= firstDay && day <= lastDay;
  const tabDay = days.includes(focusDay) && enabled(focusDay) ? focusDay : days.find(enabled);

  const preview =
    anchor !== null && hoverDay !== null
      ? { from: Math.min(anchor, hoverDay), to: Math.max(anchor, hoverDay) + DAY }
      : null;
  const shown = preview ?? selected;

  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    grid.current?.querySelector<HTMLButtonElement>(`[data-day="${focusDay}"]`)?.focus();
  }, [focusDay, month]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
    if (step === undefined || tabDay === undefined) return;
    e.preventDefault();
    const next = Math.max(firstDay, Math.min(lastDay, tabDay + step * DAY));
    moveFocus.current = true;
    setFocusDay(next);
    if (startOfUtcMonth(next) !== month) onMonthChange(startOfUtcMonth(next));
  };

  return (
    <div className="pg-cal">
      <div className="pg-cal-head">
        <button
          type="button"
          className="btn btn-sm btn-link text-secondary"
          aria-label={t('timeRange.calendar.previousMonth')}
          disabled={month <= startOfUtcMonth(min)}
          onClick={() => onMonthChange(addUtcMonths(month, -1))}
        >
          <ChevronLeft size={16} />
        </button>
        <span className="fw-semibold small" aria-live="polite">{monthLabel.format(month)}</span>
        <button
          type="button"
          className="btn btn-sm btn-link text-secondary"
          aria-label={t('timeRange.calendar.nextMonth')}
          disabled={month >= startOfUtcMonth(max)}
          onClick={() => onMonthChange(addUtcMonths(month, 1))}
        >
          <ChevronRight size={16} />
        </button>
      </div>
      <div className="pg-cal-grid" aria-hidden="true">
        {WEEKDAYS.map((name) => (
          <span key={name} className="pg-cal-weekday">{name}</span>
        ))}
      </div>
      <div
        ref={grid}
        className="pg-cal-grid"
        role="group"
        aria-label={t('timeRange.calendar.label')}
        onKeyDown={onKeyDown}
        onMouseLeave={() => setHoverDay(null)}
      >
        {Array.from({ length: leading }, (_, i) => <span key={`pad-${i}`} />)}
        {days.map((day) => {
          const inRange = touches(day, shown);
          const classes = [
            'pg-cal-day',
            inRange ? 'is-in' : '',
            inRange && !touches(day - DAY, shown) ? 'is-start' : '',
            inRange && !touches(day + DAY, shown) ? 'is-end' : '',
            compared && touches(day, compared) ? 'is-compare' : '',
            day === lastDay ? 'is-today' : '',
          ];
          return (
            <button
              key={day}
              type="button"
              data-day={day}
              className={classes.filter(Boolean).join(' ')}
              aria-label={dayLabel.format(day)}
              aria-pressed={inRange}
              disabled={!enabled(day)}
              tabIndex={day === tabDay ? 0 : -1}
              onClick={() => {
                setFocusDay(day);
                onPick(day);
              }}
              onMouseEnter={() => setHoverDay(day)}
              onFocus={() => setHoverDay(day)}
            >
              {new Date(day).getUTCDate()}
            </button>
          );
        })}
      </div>
    </div>
  );
}
