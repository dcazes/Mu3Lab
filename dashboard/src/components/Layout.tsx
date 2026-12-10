import { ChevronLeft, ChevronRight, type LucideIcon } from 'lucide-react';
import { type ReactNode, useEffect, useId, useRef, useState } from 'react';
import { cameFrom, Link, usePath } from '../lib/router';
import { PageHelp } from './PageHelp';

export function PageHeader({
  title,
  description,
  actions,
  breadcrumb,
  help,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  breadcrumb?: { label: string; to: string };
  /** "How this works", folded beside the title. */
  help?: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  // The tab, history and screen readers name the page that is open.
  useEffect(() => {
    // Badges beside the name (state, "In chat") are not part of it.
    const name = heading.current?.cloneNode(true) as HTMLElement;
    name.querySelectorAll('small, .badge').forEach((extra) => extra.remove());
    document.title = `${name.textContent?.trim()} · Mu3Lab`;
  });
  // Arriving from another page, reading starts at this page's title, unless the person is typing.
  useEffect(() => {
    const active = document.activeElement;
    if (cameFrom() && !active?.matches('input, textarea, select') && !document.querySelector('dialog[open]'))
      heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <header className="page-header">
      <div className="page-header-text">
        {breadcrumb && (
          <Link
            to={breadcrumb.to}
            className="breadcrumb"
            onClick={(event) => {
              // Back to the page this one was opened from: a step back, so its scroll position returns too.
              const plain = !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0;
              if (!plain || cameFrom() !== breadcrumb.to) return;
              event.preventDefault();
              window.history.back();
            }}
          >
            <ChevronLeft />
            {breadcrumb.label}
          </Link>
        )}
        <div className="page-title">
          <h1 ref={heading} tabIndex={-1}>
            {title}
          </h1>
          {help && <PageHelp>{help}</PageHelp>}
        </div>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="page-header-actions">{actions}</div>}
    </header>
  );
}

export function Card({
  title,
  description,
  actions,
  children,
  className = '',
  flush = false,
  collapsible = false,
  defaultOpen = true,
}: {
  title?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
  flush?: boolean;
  /** The header opens and closes the body. */
  collapsible?: boolean;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen || !collapsible);
  const note = useId();
  // The button sits inside the heading, so screen readers keep the card in the page's outline.
  const heading = (
    <div className={collapsible ? 'card-toggle-area' : undefined}>
      {title && (
        <h2>
          {collapsible ? (
            <button
              type="button"
              className="card-toggle"
              aria-expanded={open}
              aria-describedby={description ? note : undefined}
              onClick={() => setOpen(!open)}
            >
              <ChevronRight aria-hidden="true" />
              {title}
            </button>
          ) : (
            title
          )}
        </h2>
      )}
      {description && (
        <p id={note} className={collapsible ? 'card-toggle-note' : undefined}>
          {description}
        </p>
      )}
    </div>
  );
  return (
    <section
      className={`card ${flush ? 'card-flush' : ''} ${collapsible && !open ? 'card-closed' : ''} ${className}`.trim()}
    >
      {(title || actions) && (
        <header className="card-header">
          {heading}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {open && children}
    </section>
  );
}

export function EmptyState({
  icon: Icon,
  title,
  children,
  action,
  page = false,
}: {
  icon?: LucideIcon;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  /** This is the whole page, so its title is the page's one h1. */
  page?: boolean;
}) {
  const Heading = page ? 'h1' : 'h3';
  return (
    <div className="empty">
      {Icon && <Icon className="empty-icon" />}
      <Heading>{title}</Heading>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function Facts({ items }: { items: { label: string; value: ReactNode }[] }) {
  return (
    <dl className="facts">
      {items.map((item) => (
        <div key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Callout({
  tone = 'info',
  icon: Icon,
  title,
  children,
  action,
}: {
  tone?: 'info' | 'warning' | 'danger' | 'success';
  icon?: LucideIcon;
  title: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className={`callout callout-${tone}`} role={tone === 'danger' ? 'alert' : undefined}>
      {Icon && <Icon className="callout-icon" />}
      <div className="callout-text">
        <b>{title}</b>
        {children && <p>{children}</p>}
      </div>
      {action && <div className="callout-action">{action}</div>}
    </div>
  );
}

export interface TabItem {
  label: string;
  to: string;
  count?: number;
}

/** Route-backed tabs; the active tab is the longest matching prefix. */
export function Tabs({ items, label }: { items: TabItem[]; label: string }) {
  const path = usePath();
  const active = [...items].sort((a, b) => b.to.length - a.to.length).find((item) => path.startsWith(item.to));
  return (
    <nav className="tabs" aria-label={label}>
      {items.map((item) => (
        <Link
          key={item.to}
          to={item.to}
          className={item === active ? 'active' : ''}
          aria-current={item === active ? 'page' : undefined}
        >
          {item.label}
          {item.count !== undefined && <span className="tab-count">{item.count}</span>}
        </Link>
      ))}
    </nav>
  );
}

export function Collapsible({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="collapsible">
      <summary>
        <ChevronRight />
        {title}
      </summary>
      <div className="collapsible-body">{children}</div>
    </details>
  );
}
