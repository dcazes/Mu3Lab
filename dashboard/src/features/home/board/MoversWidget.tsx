import { Plus } from 'lucide-react';
import type { Mover } from '../../../api';
import { Button } from '../../../components/Button';
import { useOwnData } from './boardData';
import type { WidgetProps } from './widgets';

type List = 'gainers' | 'losers' | 'active' | 'mine';

interface MoversSettings {
  list?: List;
  symbols?: string[];
  still?: boolean;
}

const LISTS: [List, string][] = [
  ['gainers', 'Top gainers'],
  ['losers', 'Top losers'],
  ['active', 'Most traded'],
  ['mine', 'My tickers'],
];

function price(value: number | null | undefined, currency: string) {
  if (value == null) return '';
  try {
    return value.toLocaleString(undefined, { style: 'currency', currency: currency || 'USD' });
  } catch {
    return value.toFixed(2);
  }
}

function Quote({ mover }: { mover: Mover }) {
  const change = mover.change_percent ?? 0;
  return (
    <li className="mover" title={mover.name}>
      <strong>{mover.symbol}</strong>
      <span className="muted">{price(mover.price, mover.currency ?? '')}</span>
      <span className={change >= 0 ? 'tone-green' : 'tone-red'}>
        {change >= 0 ? '▲' : '▼'} {Math.abs(change).toFixed(2)}%
      </span>
    </li>
  );
}

/** The day's biggest movers (or the person's own tickers), running along the board like a ticker. */
export function MoversWidget({ widget, onConfigure }: WidgetProps) {
  const { list = 'gainers', symbols = [], still = false } = widget.settings as MoversSettings;
  const mine = list === 'mine';
  const { data, error } = useOwnData(widget, 'movers', 300, !mine || symbols.length > 0);
  if (mine && !symbols.length)
    return (
      <div className="widget-empty">
        <p>Add the tickers to run along here.</p>
        <Button variant="secondary" size="sm" icon={Plus} onClick={onConfigure}>
          Add tickers
        </Button>
      </div>
    );
  if (!data) return error ? <p className="widget-error">{error}</p> : <p className="muted">Loading…</p>;
  if (!data.movers.length) return <p className="muted">Nothing to show right now.</p>;
  // The list twice, so the second copy follows the first without a gap as it runs.
  return (
    <div className={`movers${still ? ' is-still' : ''}`} aria-label={LISTS.find(([id]) => id === list)?.[1]}>
      <ul className="movers-track" style={{ '--movers-count': data.movers.length } as React.CSSProperties}>
        {data.movers.map((mover) => (
          <Quote key={mover.symbol} mover={mover} />
        ))}
        {!still &&
          data.movers.map((mover) => (
            <li key={`again-${mover.symbol}`} className="mover-copy" aria-hidden>
              <strong>{mover.symbol}</strong>
              <span className="muted">{price(mover.price, mover.currency ?? '')}</span>
              <span className={(mover.change_percent ?? 0) >= 0 ? 'tone-green' : 'tone-red'}>
                {(mover.change_percent ?? 0) >= 0 ? '▲' : '▼'} {Math.abs(mover.change_percent ?? 0).toFixed(2)}%
              </span>
            </li>
          ))}
      </ul>
    </div>
  );
}
