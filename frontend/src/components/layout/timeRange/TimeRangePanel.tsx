import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { fmtSpan } from '@/lib/format';
import {
  compareProblem,
  DAY,
  DAY_BEFORE,
  fitCompare,
  fromInputParts,
  MINUTE,
  QUICK_MINUTES,
  rangeProblem,
  resolveCompare,
  resolveRange,
  spanMinutes,
  startOfUtcMonth,
  toInputParts,
  WEEK_BEFORE,
  type CompareSelection,
  type RangeSelection,
  type Span,
  type TimeSelection,
} from '@/lib/timeSelection';
import { RangeCalendar } from './RangeCalendar';
import { useRangeLabels } from './useRangeLabels';

const PREVIOUS: CompareSelection = { kind: 'previous' };

type CompareKey = 'previous' | 'day' | 'week' | 'custom';

function compareKey(compare: CompareSelection): CompareKey {
  if (compare.kind === 'previous') return 'previous';
  if (compare.kind === 'custom') return 'custom';
  return compare.minutes === 1440 ? 'day' : 'week';
}

interface Props {
  selection: TimeSelection;
  now: number;
  earliest: number;
  historyMinutes: number;
  onApply: (next: TimeSelection) => void;
  onCancel: () => void;
}

export function TimeRangePanel({ selection, now, earliest, historyMinutes, onApply, onCancel }: Props) {
  const { t } = useTranslation();
  const labels = useRangeLabels();
  const [range, setRange] = useState<RangeSelection>(selection.range);
  const [compare, setCompare] = useState<CompareSelection | null>(selection.compare);
  const [anchor, setAnchor] = useState<number | null>(null);
  const span = resolveRange(range, now);
  const [month, setMonth] = useState(() => startOfUtcMonth(span.to - 1));

  const problem = rangeProblem(span, now, earliest);
  const compareIssue = compare ? compareProblem(compare, span, earliest) : null;
  const selectedKey = compare ? compareKey(compare) : null;
  const dateBounds = { min: toInputParts(earliest).date, max: toInputParts(now).date };

  const problemText = {
    order: t('timeRange.problem.order'),
    future: t('timeRange.problem.future'),
    history: t('timeRange.problem.history', { duration: labels.duration(historyMinutes) }),
  };
  const compareProblemText = {
    overlap: t('timeRange.compare.problem.overlap'),
    history: t('timeRange.compare.problem.history'),
  };
  const presets: { key: CompareKey; value: CompareSelection; label: string }[] = [
    { key: 'previous', value: PREVIOUS, label: t('timeRange.compare.previous') },
    { key: 'day', value: DAY_BEFORE, label: t('timeRange.compare.day') },
    { key: 'week', value: WEEK_BEFORE, label: t('timeRange.compare.week') },
  ];

  const setAbsolute = (next: Span) => {
    setAnchor(null);
    setRange({ kind: 'absolute', ...next });
  };

  const pickDay = (day: number) => {
    const lo = anchor === null ? day : Math.min(anchor, day);
    const hi = anchor === null ? day : Math.max(anchor, day);
    setRange({ kind: 'absolute', from: Math.max(lo, earliest), to: Math.min(hi + DAY - MINUTE, now) });
    setAnchor(anchor === null ? day : null);
  };

  const pickQuick = (minutes: number) => {
    const next: RangeSelection = { kind: 'relative', minutes };
    onApply({ range: next, compare: fitCompare(compare, resolveRange(next, now), earliest) });
  };

  const customStart = compare?.kind === 'custom' ? compare.from : span.from - Math.ceil((span.to - span.from) / DAY) * DAY;
  const customSpan = resolveCompare({ kind: 'custom', from: customStart }, span);
  const customIssue = compareProblem({ kind: 'custom', from: customStart }, span, earliest);

  return (
    <form
      className="pg-range-panel"
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem && !compareIssue) onApply({ range, compare });
      }}
    >
      <div className="pg-range-quick" role="group" aria-label={t('timeRange.quick')}>
        {QUICK_MINUTES.map((minutes) => {
          const active = range.kind === 'relative' && range.minutes === minutes;
          const blocked = minutes > historyMinutes;
          return (
            <button
              key={minutes}
              type="button"
              className={`pg-range-quick-item${active ? ' active' : ''}`}
              aria-pressed={active}
              disabled={blocked}
              title={blocked ? t('table.upgradeRetention') : undefined}
              onClick={() => pickQuick(minutes)}
            >
              {labels.range({ kind: 'relative', minutes }, span)}
            </button>
          );
        })}
      </div>

      <div className="pg-range-main">
        <RangeCalendar
          month={month}
          onMonthChange={setMonth}
          selected={span}
          compared={compare && !compareIssue ? resolveCompare(compare, span) : null}
          anchor={anchor}
          min={earliest}
          max={now}
          onPick={pickDay}
        />
        <div className="pg-range-edges">
          <InstantInputs
            legend={t('timeRange.from')}
            dateLabel={t('timeRange.fromDate')}
            timeLabel={t('timeRange.fromTime')}
            value={span.from}
            bounds={dateBounds}
            onChange={(from) => setAbsolute({ from, to: span.to })}
          />
          <InstantInputs
            legend={t('timeRange.to')}
            dateLabel={t('timeRange.toDate')}
            timeLabel={t('timeRange.toTime')}
            value={span.to}
            bounds={dateBounds}
            onChange={(to) => setAbsolute({ from: span.from, to })}
          />
        </div>
        {problem ? (
          <p className="small text-danger mb-0" role="alert">{problemText[problem]}</p>
        ) : null}
      </div>

      <div className="pg-range-compare">
        <div className="form-check form-switch mb-0">
          <input
            id="pg-range-compare"
            type="checkbox"
            role="switch"
            className="form-check-input"
            checked={compare !== null}
            onChange={(e) => setCompare(e.target.checked ? (fitCompare(DAY_BEFORE, span, earliest) ?? PREVIOUS) : null)}
          />
          <label className="form-check-label fw-semibold" htmlFor="pg-range-compare">
            {t('timeRange.compare.toggle')}
          </label>
        </div>
        {compare === null ? (
          <p className="small text-secondary mb-0">{t('timeRange.compare.hint')}</p>
        ) : (
          <div className="d-flex flex-column gap-1" role="radiogroup" aria-label={t('timeRange.compare.toggle')}>
            {presets.map(({ key, value, label }) => {
              const issue = compareProblem(value, span, earliest);
              const other = resolveCompare(value, span);
              const selected = selectedKey === key;
              return (
                <label key={key} className={`pg-range-option${selected ? ' is-selected' : ''}`}>
                  <input
                    type="radio"
                    name="pg-range-compare-kind"
                    className="form-check-input"
                    checked={selected}
                    disabled={issue !== null && !selected}
                    onChange={() => setCompare(value)}
                  />
                  <span>
                    <span className="d-block">{label}</span>
                    <span className={`d-block small ${issue && selected ? 'text-danger' : 'text-secondary'}`}>
                      {issue ? compareProblemText[issue] : fmtSpan(other.from, other.to)}
                    </span>
                  </span>
                </label>
              );
            })}
            <label className={`pg-range-option${selectedKey === 'custom' ? ' is-selected' : ''}`}>
              <input
                type="radio"
                name="pg-range-compare-kind"
                className="form-check-input"
                checked={selectedKey === 'custom'}
                onChange={() => setCompare({ kind: 'custom', from: customStart })}
              />
              <span>
                <span className="d-block">{t('timeRange.compare.custom')}</span>
                {selectedKey === 'custom' ? (
                  <span className={`d-block small ${customIssue ? 'text-danger' : 'text-secondary'}`}>
                    {customIssue ? compareProblemText[customIssue] : fmtSpan(customSpan.from, customSpan.to)}
                  </span>
                ) : null}
              </span>
            </label>
            {selectedKey === 'custom' ? (
              <InstantInputs
                legend={t('timeRange.compare.customStart')}
                dateLabel={t('timeRange.compare.customDate')}
                timeLabel={t('timeRange.compare.customTime')}
                value={customStart}
                bounds={dateBounds}
                onChange={(from) => setCompare({ kind: 'custom', from })}
              />
            ) : null}
          </div>
        )}
      </div>

      <div className="pg-range-footer">
        <span className="small text-secondary">
          {problem ? null : (
            <>
              <span className="text-body">{fmtSpan(span.from, span.to)}</span>
              {' · '}
              {labels.duration(spanMinutes(span))}
              {' · '}
            </>
          )}
          <span title={t('table.utcNote')}>{t('timeRange.utc')}</span>
        </span>
        <div className="d-flex gap-2">
          <button type="button" className="btn btn-sm btn-outline-secondary" onClick={onCancel}>
            {t('common.cancel')}
          </button>
          <button type="submit" className="btn btn-sm btn-primary" disabled={problem !== null || compareIssue !== null}>
            {t('timeRange.apply')}
          </button>
        </div>
      </div>
    </form>
  );
}

function InstantInputs({
  legend,
  dateLabel,
  timeLabel,
  value,
  bounds,
  onChange,
}: {
  legend: string;
  dateLabel: string;
  timeLabel: string;
  value: number;
  bounds: { min: string; max: string };
  onChange: (ms: number) => void;
}) {
  const parts = toInputParts(value);
  const change = (date: string, time: string) => {
    const ms = fromInputParts(date, time);
    if (ms !== null) onChange(ms);
  };
  return (
    <fieldset className="pg-range-edge">
      <legend>{legend}</legend>
      <input
        type="date"
        className="form-control form-control-sm"
        aria-label={dateLabel}
        value={parts.date}
        min={bounds.min}
        max={bounds.max}
        required
        onChange={(e) => change(e.target.value, parts.time)}
      />
      <input
        type="time"
        className="form-control form-control-sm"
        aria-label={timeLabel}
        value={parts.time}
        required
        onChange={(e) => change(parts.date, e.target.value)}
      />
    </fieldset>
  );
}
