import type { DatesSetArg, EventInput, EventSourceFuncArg } from '@fullcalendar/core';
import dayGridPlugin from '@fullcalendar/daygrid';
import interactionPlugin from '@fullcalendar/interaction';
import listPlugin from '@fullcalendar/list';
import FullCalendar from '@fullcalendar/react';
import { ChevronLeft, ChevronRight, Plus, Trash2 } from 'lucide-react';
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { api, type CalendarEvents, deleteApi, postJsonApi } from '../../../api';
import { Button } from '../../../components/Button';
import { Segmented } from '../../../components/Segmented';
import { useApi } from '../../../lib/useApi';
import { errorText } from '../../../lib/format';
import { Link } from '../../../lib/router';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

type View = 'month' | 'week';
interface CalendarWidgetSettings {
  view?: 'upcoming' | View;
  week_start?: 'sunday' | 'monday';
}

// FullCalendar draws both views: a month grid, and the week as a list of each day's events.
const FC_VIEW = { month: 'dayGridMonth', week: 'listWeek' } as const;
const clock = (date: Date) => date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

/** Fetches the shown range from the same API as the Calendar page; FullCalendar asks again on each move. */
async function loadEvents(info: EventSourceFuncArg): Promise<EventInput[]> {
  const params = new URLSearchParams({ start: info.startStr, end: info.endStr, limit: '100' });
  const body = await api<CalendarEvents>(`/api/v1/calendar/events?${params}`);
  if (body.ok === false) throw new Error(body.error || 'The calendar could not be loaded.');
  return body.events.map((event) => ({
    id: event.id,
    title: event.title || 'Untitled',
    start: event.start,
    end: event.end,
    allDay: event.all_day,
  }));
}

/** The time, once a minute: the agenda drops what has ended and moves on to tomorrow at midnight. */
function useMinute() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

/** An all-day date ("2026-12-10") is that day here, not midnight in London (which is the day before west of it). */
export const parseWhen = (value: string) => new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T00:00` : value);

const dayKey = (date: Date) => `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;

const addDays = (date: Date, days: number) => {
  const next = new Date(date);
  next.setDate(next.getDate() + days);
  return next;
};
const isoDay = (date: Date) =>
  `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;

/** "Today", "Tomorrow", then "Sat 13 Dec". */
function dayName(day: Date, today: Date) {
  if (dayKey(day) === dayKey(today)) return 'Today';
  if (dayKey(day) === dayKey(addDays(today, 1))) return 'Tomorrow';
  return day.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
}

type Event = CalendarEvents['events'][number];

/** A new event in a few taps: what, which day, and a start time (none: all day) with a length. */
function QuickAdd({ onDone }: { onDone: (added: boolean) => void }) {
  const [title, setTitle] = useState('');
  const [day, setDay] = useState(() => isoDay(new Date()));
  const [time, setTime] = useState('');
  const [minutes, setMinutes] = useState('60');
  const [saving, setSaving] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    try {
      const start = time ? new Date(`${day}T${time}`) : null;
      await postJsonApi('/api/v1/calendar/events', {
        title: title.trim(),
        all_day: !start,
        start: start ? start.toISOString() : day,
        end: start
          ? new Date(start.getTime() + Number(minutes) * 60_000).toISOString()
          : isoDay(addDays(parseWhen(day), 1)),
      });
      toast.success(`Added ${title.trim()}`);
      onDone(true);
    } catch (cause) {
      toast.error(`Not added: ${errorText(cause)}`);
    } finally {
      setSaving(false);
    }
  };
  return (
    <form className="cal-add" onSubmit={(event) => void submit(event)}>
      <input
        aria-label="What"
        placeholder="What’s happening?"
        required
        maxLength={256}
        autoFocus
        value={title}
        onChange={(event) => setTitle(event.target.value)}
      />
      <div className="cal-add-row">
        <input type="date" aria-label="Day" required value={day} onChange={(event) => setDay(event.target.value)} />
        <input
          type="time"
          aria-label="Starts at (leave empty for all day)"
          title="Leave empty for all day"
          value={time}
          onChange={(event) => setTime(event.target.value)}
        />
        {time && (
          <select aria-label="How long" value={minutes} onChange={(event) => setMinutes(event.target.value)}>
            <option value="30">30 min</option>
            <option value="60">1 hour</option>
            <option value="90">1½ hours</option>
            <option value="120">2 hours</option>
            <option value="180">3 hours</option>
          </select>
        )}
      </div>
      <div className="cal-add-row">
        <Button type="submit" variant="primary" size="sm" loading={saving}>
          Add {time ? 'event' : 'all-day event'}
        </Button>
        <Button size="sm" onClick={() => onDone(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/** One event: its time, title and a coloured edge; tapping it shows what can be done with it. */
function EventRow({ event, start, end, onDeleted }: { event: Event; start: Date; end: Date; onDeleted: () => void }) {
  const [open, setOpen] = useState(false);
  const time = event.all_day ? 'All day' : `${clock(start)} – ${clock(end)}`;
  const remove = async () => {
    try {
      await deleteApi(`/api/v1/calendar/events/${encodeURIComponent(event.id)}`, { revision: event.revision ?? '' });
      toast.success(`Deleted ${event.title || 'the event'}`);
      onDeleted();
    } catch (cause) {
      toast.error(`Not deleted: ${errorText(cause)}`);
    }
  };
  return (
    <li className={`cal-event${open ? ' is-open' : ''}${event.all_day ? ' is-all-day' : ''}`}>
      <button type="button" className="cal-event-main" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="cal-event-title">{event.title || 'Untitled'}</span>
        <span className="cal-event-time">{time}</span>
      </button>
      {open && (
        <span className="cal-event-actions">
          <Link to="/calendar" className="widget-link">
            Open in Calendar
          </Link>
          {event.editable !== false && (
            <button type="button" className="cal-event-delete" onClick={() => void remove()}>
              <Trash2 aria-hidden />
              Delete
            </button>
          )}
        </span>
      )}
    </li>
  );
}

/**
 * Upcoming: today's date large, then the next events day by day ("Today", "Tomorrow", "Sat 13 Dec"),
 * as many days as fit, with Add for a new one. Tapping an event opens it, or deletes it.
 */
function Upcoming({ short }: { short: boolean }) {
  const now = useMinute();
  const [adding, setAdding] = useState(false);
  const first = new Date(now);
  first.setHours(0, 0, 0, 0);
  const until = addDays(first, 30);
  const params = new URLSearchParams({ start: first.toISOString(), end: until.toISOString(), limit: '60' });
  const { data, error, reload } = useApi<CalendarEvents>(`/api/v1/calendar/events?${params}`, {
    interval: 5 * 60_000,
  });
  const events = (data?.events ?? [])
    .map((event) => ({ event, start: parseWhen(event.start), end: parseWhen(event.end || event.start) }))
    // Still on: an all-day event lasts the day, a timed one until it ends.
    .filter(({ event, end }) => (event.all_day ? end.getTime() > first.getTime() : end.getTime() > now))
    .sort((a, b) => a.start.getTime() - b.start.getTime());
  // Each event under the day it starts on (or today, for one that began before and is still on).
  const days = new Map<string, { day: Date; items: typeof events }>();
  for (const item of events) {
    const day =
      item.start < first ? first : new Date(item.start.getFullYear(), item.start.getMonth(), item.start.getDate());
    const entry = days.get(dayKey(day)) ?? { day, items: [] };
    entry.items.push(item);
    days.set(dayKey(day), entry);
  }
  const today = new Date(now);
  if (adding)
    return (
      <QuickAdd
        onDone={(added) => {
          setAdding(false);
          if (added) void reload();
        }}
      />
    );
  return (
    <div className={`cal-upcoming${short ? ' is-short' : ''}`}>
      <div className="cal-upcoming-head">
        <p className="cal-agenda-date">
          <strong>{today.getDate()}</strong>
          <span>
            {today.toLocaleDateString(undefined, { weekday: 'long' })}
            {!short && <small>{today.toLocaleDateString(undefined, { month: 'long' })}</small>}
          </span>
        </p>
        <button type="button" className="cal-add-button" onClick={() => setAdding(true)} aria-label="Add an event">
          <Plus aria-hidden />
          {!short && 'Add'}
        </button>
      </div>
      {error || data?.ok === false ? (
        <p className="widget-error">{error || data?.error || 'The calendar could not be loaded.'}</p>
      ) : !data ? (
        <p className="muted">Loading…</p>
      ) : days.size ? (
        <ol className="cal-days" aria-label="Coming up">
          {[...days.values()].map(({ day, items }) => (
            <li key={dayKey(day)}>
              <h4 className={dayKey(day) === dayKey(today) ? 'is-today' : undefined}>{dayName(day, today)}</h4>
              <ul>
                {items.map(({ event, start, end }) => (
                  <EventRow
                    key={`${event.id}-${event.start}`}
                    event={event}
                    start={start}
                    end={end}
                    onDeleted={() => void reload()}
                  />
                ))}
              </ul>
            </li>
          ))}
        </ol>
      ) : (
        <p className="muted cal-agenda-empty">Nothing in the next 30 days.</p>
      )}
    </div>
  );
}

/**
 * The person's own calendar, the same one the Calendar page shows. With room, FullCalendar draws it
 * (as the page does): a month with as many events as each day has room for, or the week as a list;
 * picking a day, or a day's "+ more", opens its week. Without room for that, the next events.
 */
export function CalendarWidget({ widget, onSetting }: WidgetProps) {
  const { width, height } = useBox();
  const measured = width > 0;
  const chosen = (widget.settings as CalendarWidgetSettings).view;
  const roomy = !measured || (width >= 300 && height >= 200);
  const view: 'upcoming' | View = roomy && (chosen === 'month' || chosen === 'week') ? chosen : 'upcoming';
  const switcher = roomy && onSetting && (
    <Segmented
      label="Calendar view"
      className="cal-views"
      value={view}
      options={(['upcoming', 'week', 'month'] as const).map((value) => ({
        value,
        label: width < 380 ? value[0].toUpperCase() : value[0].toUpperCase() + value.slice(1),
        title: value[0].toUpperCase() + value.slice(1),
      }))}
      onChange={(value) => onSetting({ view: value })}
    />
  );
  if (view === 'upcoming')
    return (
      <div className="cal-wrap">
        {switcher && <div className="cal-switch">{switcher}</div>}
        <Upcoming short={measured && (height < 160 || width < 220)} />
      </div>
    );
  return (
    <FullCalendarWidget key={view} widget={widget} view={view} width={width} height={height} switcher={switcher} />
  );
}

function FullCalendarWidget({
  widget,
  view: opensOn,
  width,
  height,
  switcher,
}: {
  widget: WidgetProps['widget'];
  view: View;
  width: number;
  height: number;
  switcher: ReactNode;
}) {
  const settings = widget.settings as CalendarWidgetSettings;
  const calendar = useRef<FullCalendar>(null);
  // A month in a small widget leaves each day about one line: it marks its events with dots instead.
  const compact = width < 440 || height < 320;
  const narrow = width < 380;
  const [shown, setShown] = useState<{ view: View; start: Date; end: Date; title: string } | null>(null);
  const [problem, setProblem] = useState('');
  // How many events the shown month or week has; an empty month says so, as the week list does.
  const [count, setCount] = useState<number | null>(null);

  const show = (view: View, date?: Date) => calendar.current?.getApi().changeView(FC_VIEW[view], date);
  // Events come from FullCalendar's own fetching; this only checks again every five minutes.
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') calendar.current?.getApi().refetchEvents();
    }, 5 * 60_000);
    return () => window.clearInterval(timer);
  }, []);
  const view = shown?.view ?? opensOn;
  const now = new Date();
  const isToday = !shown || (now >= shown.start && now < shown.end);
  const short = (date: Date) => date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  const title = !shown
    ? ''
    : view === 'month'
      ? narrow
        ? shown.start.toLocaleDateString(undefined, { month: 'short', year: 'numeric' })
        : shown.title
      : `${short(shown.start)} – ${short(new Date(shown.end.getTime() - 1))}`;

  return (
    <div className={`cal cal-${view}${compact ? ' cal-compact' : ''}`}>
      <div className="cal-bar">
        <span className="cal-title">{title}</span>
        <div className="cal-nav">
          <button type="button" aria-label={`Previous ${view}`} onClick={() => calendar.current?.getApi().prev()}>
            <ChevronLeft />
          </button>
          {!isToday && (
            <button type="button" className="cal-today" onClick={() => calendar.current?.getApi().today()}>
              Today
            </button>
          )}
          <button type="button" aria-label={`Next ${view}`} onClick={() => calendar.current?.getApi().next()}>
            <ChevronRight />
          </button>
        </div>
        {switcher}
      </div>
      {problem && (
        <p className="cal-problem">
          <span className="widget-error">{problem}</span>{' '}
          <Link to="/calendar" className="widget-link">
            Open calendar
          </Link>
        </p>
      )}
      {!problem && view === 'month' && count === 0 && <p className="muted cal-empty">Nothing on this month</p>}
      <div className="cal-body">
        <FullCalendar
          ref={calendar}
          plugins={[dayGridPlugin, listPlugin, interactionPlugin]}
          initialView={FC_VIEW[opensOn]}
          headerToolbar={false}
          // Fills the widget; the month shrinks its rows to fit and the list scrolls.
          height="100%"
          expandRows
          firstDay={settings.week_start === 'monday' ? 1 : 0}
          fixedWeekCount={false}
          // As many events as each day has room for, then "+2"; a compact month shows only dots.
          dayMaxEvents={compact ? 0 : true}
          moreLinkContent={(info) =>
            compact ? (
              <span className="cal-dots" aria-label={`${info.num} ${info.num === 1 ? 'event' : 'events'}`}>
                {Array.from({ length: Math.min(info.num, 3) }, (_, index) => (
                  <i key={index} />
                ))}
              </span>
            ) : (
              // Always an element: FullCalendar keeps the old dots if this switches to plain text.
              <span>+{info.num}</span>
            )
          }
          moreLinkClick={FC_VIEW.week}
          dayHeaderFormat={{ weekday: 'narrow' }}
          eventTimeFormat={({ date }) => clock(new Date(date.year, date.month, date.day, date.hour, date.minute))}
          listDayFormat={{ weekday: 'short', day: 'numeric' }}
          listDaySideFormat={false}
          noEventsContent="Nothing on this week"
          events={loadEvents}
          eventSourceSuccess={(list) => {
            setProblem('');
            return list;
          }}
          eventSourceFailure={(error) => setProblem(errorText(error))}
          eventsSet={(events) => setCount(events.length)}
          dateClick={(info) => {
            if (info.view.type === FC_VIEW.month) show('week', info.date);
          }}
          datesSet={(info: DatesSetArg) =>
            setShown({
              view: info.view.type === FC_VIEW.month ? 'month' : 'week',
              start: info.view.currentStart,
              end: info.view.currentEnd,
              title: info.view.title,
            })
          }
        />
      </div>
    </div>
  );
}
