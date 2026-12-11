import { Plus } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import { toast } from 'sonner';
import { type HomeWidgetActionResult, type HomeWidgetKind, postJsonApi } from '../../../api';
import { Button } from '../../../components/Button';
import { Picker } from '../../../components/Picker';
import { errorText } from '../../../lib/format';
import { refreshWidget, SavedBanner, Unavailable } from './AppWidget';
import { useWidgetData } from './boardData';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

interface BudgetView {
  month?: string;
  spent?: number;
  budgeted?: number;
  categories?: { name: string; spent: number; budgeted: number }[];
  recent?: { date: string; payee: string; amount: number; category: string }[];
  accounts?: { id: string; name: string }[];
  choices?: { id: string; name: string }[];
}

const money = (value: number) =>
  value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** Spent against budgeted as a ring: the accent while there is room, amber once it is over. */
function Ring({ share, over }: { share: number; over: boolean }) {
  const radius = 42;
  const around = 2 * Math.PI * radius;
  return (
    <svg viewBox="0 0 100 100" className={`budget-ring${over ? ' is-over' : ''}`} aria-hidden>
      <circle cx="50" cy="50" r={radius} className="budget-ring-track" />
      <circle
        cx="50"
        cy="50"
        r={radius}
        className="budget-ring-spent"
        strokeDasharray={around}
        strokeDashoffset={around * (1 - Math.min(1, share))}
      />
    </svg>
  );
}

function AddPurchase({
  widget,
  view,
  onDone,
}: {
  widget: WidgetProps['widget'];
  view: BudgetView;
  onDone: () => void;
}) {
  const accounts = view.accounts ?? [];
  const [amount, setAmount] = useState('');
  const [payee, setPayee] = useState('');
  const [category, setCategory] = useState('');
  const [account, setAccount] = useState(accounts[0]?.id ?? '');
  const [saving, setSaving] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    try {
      await postJsonApi<HomeWidgetActionResult>(`/api/v1/home/widgets/${encodeURIComponent(widget.kind)}/action`, {
        action: 'add',
        data: { amount, payee, category, account },
        settings: {},
      });
      toast.success(`Added ${money(Number(amount))}${payee ? ` at ${payee}` : ''}`);
      onDone();
    } catch (cause) {
      toast.error(`Not added: ${errorText(cause)}`);
    } finally {
      setSaving(false);
    }
  };
  return (
    <form className="budget-add" onSubmit={(event) => void submit(event)}>
      <label>
        <span>Amount</span>
        <input
          inputMode="decimal"
          required
          autoFocus
          pattern="[0-9]+([.,][0-9]{1,2})?"
          value={amount}
          onChange={(event) => setAmount(event.target.value.replace(',', '.'))}
          placeholder="0.00"
        />
      </label>
      <label>
        <span>Where</span>
        <input value={payee} maxLength={100} onChange={(event) => setPayee(event.target.value)} placeholder="Shop" />
      </label>
      <div className="budget-add-row">
        <Picker
          label="Category"
          value={category}
          placeholder="Category"
          options={(view.choices ?? []).map((item) => ({ value: item.id, label: item.name }))}
          onChange={setCategory}
        />
        {accounts.length > 1 && (
          <Picker
            label="Account"
            value={account}
            options={accounts.map((item) => ({ value: item.id, label: item.name }))}
            onChange={setAccount}
          />
        )}
      </div>
      <div className="budget-add-row">
        <Button type="submit" variant="primary" size="sm" loading={saving}>
          Add purchase
        </Button>
        <Button size="sm" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/**
 * The budget this month: what is left as a ring, each category's spending against its budget as a bar,
 * the latest purchases, and adding a purchase right here (saved to Actual Budget as the viewer).
 */
export function BudgetWidget({ widget, kind, onConfigure }: WidgetProps & { kind?: HomeWidgetKind }) {
  const { height } = useBox();
  const { data, error, reload } = useWidgetData(widget, kind?.refresh_seconds ?? 1800);
  const [adding, setAdding] = useState(false);
  const tiny = height > 0 && height < 130;
  if (!data) return error ? <p className="appw-state appw-error">{error}</p> : <p className="muted">Loading…</p>;
  const stale = data.state !== 'ok' && Boolean(data.saved);
  const retry = () =>
    void refreshWidget(widget.kind)
      .catch(() => undefined)
      .then(() => reload());
  if (data.state !== 'ok' && !stale)
    return <Unavailable data={data} onRetry={retry} onConfigure={onConfigure} takesKey={false} tiny={tiny} />;
  const view = (data.view ?? {}) as BudgetView;
  if (adding)
    return (
      <AddPurchase
        widget={widget}
        view={view}
        onDone={() => {
          setAdding(false);
          retry();
        }}
      />
    );
  const spent = view.spent ?? 0;
  const budgeted = view.budgeted ?? 0;
  const left = budgeted - spent;
  const over = budgeted > 0 && left < 0;
  const roomForBars = height === 0 || height >= 240;
  const roomForRecent = height === 0 || height >= 400;
  return (
    <div className="budget">
      {stale && <SavedBanner data={data} onRetry={retry} tiny={tiny} />}
      <div className="budget-head">
        {budgeted > 0 && <Ring share={spent / budgeted} over={over} />}
        <div className="budget-figures">
          <strong className={over ? 'is-over' : undefined}>
            {budgeted > 0 ? money(Math.abs(left)) : money(spent)}
          </strong>
          <span className="muted">
            {budgeted > 0
              ? `${over ? 'over' : 'left'} of ${money(budgeted)} in ${view.month ?? 'this month'}`
              : `spent in ${view.month ?? 'this month'}`}
          </span>
        </div>
        {!stale && (
          <button type="button" className="budget-add-button" onClick={() => setAdding(true)} title="Add a purchase">
            <Plus aria-hidden />
            Add
          </button>
        )}
      </div>
      {roomForBars && (view.categories?.length ?? 0) > 0 && (
        <ul className="budget-bars" aria-label="Spending by category">
          {view.categories?.slice(0, roomForRecent ? 5 : 4).map((item) => {
            const share = item.budgeted > 0 ? item.spent / item.budgeted : 0;
            return (
              <li key={item.name}>
                <span className="budget-bar-name">{item.name}</span>
                <span className="budget-bar-amount muted">
                  {money(item.spent)}
                  {item.budgeted > 0 ? ` / ${money(item.budgeted)}` : ''}
                </span>
                <span className="budget-bar" aria-hidden>
                  <span
                    className={share > 1 ? 'is-over' : undefined}
                    style={{ width: `${Math.min(100, item.budgeted > 0 ? share * 100 : 100)}%` }}
                  />
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {roomForRecent && (view.recent?.length ?? 0) > 0 && (
        <ul className="budget-recent" aria-label="Latest purchases">
          {view.recent?.slice(0, 4).map((item, index) => (
            <li key={`${item.date}-${index}`}>
              <span>{item.payee || item.category || 'Purchase'}</span>
              <span className={item.amount > 0 ? 'is-in' : undefined}>{money(Math.abs(item.amount))}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
