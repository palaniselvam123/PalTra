"use client";

import { Fragment, useCallback, useEffect, useId, useRef, useState } from "react";
import clsx from "clsx";
import { ArrowDown, ArrowUp, Columns3, RotateCcw, X } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";

/** Props to spread on a header cell so it can be dragged onto another one. */
export type DragThProps = {
  draggable: true;
  onDragStart: (e: React.DragEvent) => void;
  onDragOver: (e: React.DragEvent) => void;
  onDragLeave: () => void;
  onDrop: (e: React.DragEvent) => void;
  onDragEnd: () => void;
  className: string;
  "aria-roledescription": string;
  /** The column's key and its table's store key: the Columns menu reads each column's heading by them. */
  "data-col": string;
  "data-colgroup": string;
};

function readList(storeKey: string): unknown[] | null {
  try {
    const raw = localStorage.getItem(storeKey);
    const saved = raw ? JSON.parse(raw) : null;
    return Array.isArray(saved) ? saved : null;
  } catch {
    return null;
  }
}

const CHANGED = "paltra:columns";

function writeList(storeKey: string, list: string[]) {
  try {
    localStorage.setItem(storeKey, JSON.stringify(list));
  } catch {
    /* private mode: the choice lasts until the page reloads */
  }
  // Two tables that share a key (the blotter's open and closed trades) follow each other at once.
  window.dispatchEvent(new CustomEvent(CHANGED, { detail: storeKey.replace(/\.hidden$/, "") }));
}

/** The saved order of columns that still exist; a column added since lands next to the one before it by default. */
function readOrder<K extends string>(storeKey: string, defaults: readonly K[]): K[] {
  const saved = readList(storeKey);
  if (!saved) return [...defaults];
  const kept = saved.filter((k): k is K => defaults.includes(k as K));
  defaults.forEach((k, i) => {
    if (kept.includes(k)) return;
    // After the nearest column before it (by default) that the saved order has, else first.
    let at = 0;
    for (let j = i - 1; j >= 0; j--) {
      const before = kept.indexOf(defaults[j]);
      if (before >= 0) {
        at = before + 1;
        break;
      }
    }
    kept.splice(at, 0, k);
  });
  return kept;
}

function readHidden<K extends string>(storeKey: string, defaults: readonly K[]): K[] {
  const saved = readList(`${storeKey}.hidden`);
  return saved ? saved.filter((k): k is K => defaults.includes(k as K)) : [];
}

/**
 * A table's columns: their order (drag one header onto another, or move it in the Columns menu) and which are hidden
 * (the Columns menu), remembered in this browser under `storeKey`. `order` is the columns to draw, in order, without
 * the hidden ones, so a table that draws `order` hides them in its header and its rows alike. Display only.
 */
export function useColumnOrder<K extends string>(storeKey: string, defaults: readonly K[]) {
  const [all, setAll] = useState<K[]>([...defaults]);
  const [hidden, setHidden] = useState<K[]>([]);
  const [dragging, setDragging] = useState<K | null>(null);
  const [over, setOver] = useState<K | null>(null);

  useEffect(() => {
    const read = () => {
      setAll(readOrder(storeKey, defaults));
      setHidden(readHidden(storeKey, defaults));
    };
    read();
    const onChange = (e: Event) => {
      if ((e as CustomEvent<string>).detail === storeKey) read();
    };
    window.addEventListener(CHANGED, onChange);
    return () => window.removeEventListener(CHANGED, onChange);
    // `defaults` is a fixed list per table.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storeKey]);

  const saveOrder = useCallback(
    (next: K[]) => {
      setAll(next);
      writeList(storeKey, next);
    },
    [storeKey]
  );
  const saveHidden = useCallback(
    (next: K[]) => {
      setHidden(next);
      writeList(`${storeKey}.hidden`, next);
    },
    [storeKey]
  );

  const order = all.filter((k) => !hidden.includes(k));

  const move = (from: K, to: K) => {
    if (from === to) return;
    const next = all.filter((k) => k !== from);
    const at = next.indexOf(to);
    // Dropped on a column to the right: land after it; to the left: before it.
    next.splice(all.indexOf(from) < all.indexOf(to) ? at + 1 : at, 0, from);
    saveOrder(next);
  };

  /** One place left (-1) or right (+1) among the columns shown, from the Columns menu. */
  const step = (k: K, dir: -1 | 1) => {
    const shown = order;
    const i = shown.indexOf(k);
    const target = shown[i + dir];
    if (i < 0 || target == null) return;
    move(k, target);
  };

  const toggle = (k: K) => {
    if (hidden.includes(k)) saveHidden(hidden.filter((h) => h !== k));
    else if (order.length > 1) saveHidden([...hidden, k]); // never the last column
  };

  const dragProps = (k: K): DragThProps => ({
    draggable: true,
    "aria-roledescription": "draggable column",
    "data-col": k,
    "data-colgroup": storeKey,
    onDragStart: (e) => {
      setDragging(k);
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", k);
    },
    onDragOver: (e) => {
      if (dragging == null) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      if (over !== k) setOver(k);
    },
    onDragLeave: () => setOver((cur) => (cur === k ? null : cur)),
    onDrop: (e) => {
      e.preventDefault();
      if (dragging != null) move(dragging, k);
      setDragging(null);
      setOver(null);
    },
    onDragEnd: () => {
      setDragging(null);
      setOver(null);
    },
    className: clsx(
      "cursor-grab select-none active:cursor-grabbing",
      dragging === k && "opacity-40",
      over === k && dragging != null && dragging !== k && "bg-accentSky/10 shadow-[inset_2px_0_0_rgb(var(--c-sky))]"
    ),
  });

  const moved = all.join("|") !== defaults.join("|") || hidden.length > 0;
  const reset = () => {
    saveOrder([...defaults]);
    saveHidden([]);
  };
  const showAll = () => saveHidden([]);
  return { order, all, hidden, dragProps, moved, reset, step, toggle, showAll, storeKey };
}

/** Render a row's cells (or a header's cells) in the chosen column order. */
export function inOrder<K extends string>(order: readonly K[], cells: Record<K, React.ReactNode>) {
  return order.map((k) => <Fragment key={k}>{cells[k]}</Fragment>);
}

type ColsOf<K extends string> = ReturnType<typeof useColumnOrder<K>>;

/** "Entry_time" → "Entry time", for a column whose heading is not on the page. */
function humanize(key: string): string {
  const words = key.replace(/[_-]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : key;
}

const LABELS_STORE = "columns.labels.v1";

/** A header cell's words without its sort arrows and "New" chip, so the name stays the same. */
export function headingText(el: Element): string {
  const copy = el.cloneNode(true) as Element;
  copy.querySelectorAll("[data-newtag], svg, [aria-hidden='true']").forEach((n) => n.remove());
  return (copy.textContent || "").replace(/[▲▼↑↓⇅↕△▽]/g, "").replace(/\s+/g, " ").trim();
}

function readLabels(): Record<string, Record<string, string>> {
  try {
    const raw = JSON.parse(localStorage.getItem(LABELS_STORE) || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch {
    return {};
  }
}

/**
 * The headings of a table's columns as the page shows them (its header cells carry `data-col` from dragProps), kept in
 * this browser so a hidden column keeps its name in the menu.
 */
function headings(storeKey: string, keys: readonly string[]): { names: Record<string, string>; onPage: Set<string> } {
  const all = readLabels();
  const names: Record<string, string> = { ...(all[storeKey] ?? {}) };
  const onPage = new Set<string>();
  document.querySelectorAll(`[data-colgroup="${CSS.escape(storeKey)}"][data-col]`).forEach((el) => {
    const key = el.getAttribute("data-col");
    if (!key) return;
    onPage.add(key);
    const text = headingText(el);
    if (text) names[key] = text.slice(0, 48);
  });
  all[storeKey] = names;
  try {
    localStorage.setItem(LABELS_STORE, JSON.stringify(all));
  } catch {
    /* private mode */
  }
  const out: Record<string, string> = {};
  for (const k of keys) out[k] = names[k] || humanize(k);
  return { names: out, onPage };
}

/** The Columns button and its menu: tick a column to show or hide it, move it up or down, show all, reset. */
export function ColumnMenu<K extends string>({ cols, labels }: { cols: ColsOf<K>; labels?: Partial<Record<K, string>> }) {
  const [open, setOpen] = useState(false);
  const [names, setNames] = useState<Record<string, string>>({});
  const [onPage, setOnPage] = useState<Set<string>>(new Set());
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const read = headings(cols.storeKey, cols.all);
    setNames({ ...read.names, ...(labels ?? {}) });
    setOnPage(read.onPage);
    const away = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("keydown", esc);
    };
  }, [open, cols.storeKey, cols.all, labels]);

  const shown = cols.all.length - cols.hidden.length;
  return (
    <div ref={box} className="relative inline-block">
      <button
        ref={button}
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex min-h-7 items-center gap-1 rounded px-1.5 text-accentSky hover:bg-white/5"
        title="Choose which columns this table shows and their order"
      >
        <Columns3 size={12} aria-hidden /> Columns{cols.hidden.length ? ` (${cols.hidden.length} hidden)` : ""}
      </button>
      {open ? (
        <div
          id={id}
          role="dialog"
          aria-label="Columns of this table"
          className="absolute left-0 top-full z-50 mt-1 w-72 rounded-lg border border-border bg-surface p-2 text-xs text-slate-200 shadow-pop"
        >
          <div className="mb-1 flex items-center justify-between gap-2 px-1">
            <span className="font-semibold uppercase tracking-wider text-slate-400">Columns</span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close the columns menu"
              className="inline-flex h-7 w-7 items-center justify-center rounded hover:bg-white/5"
            >
              <X size={13} aria-hidden />
            </button>
          </div>
          <p className="mb-1.5 px-1 text-[11px] text-slate-400">
            Tick to show, untick to hide. The arrows move a column left or right. Kept in this browser.
          </p>
          <ul className="max-h-80 space-y-0.5 overflow-y-auto pr-1">
            {cols.all.map((k) => {
              const off = cols.hidden.includes(k);
              const i = cols.order.indexOf(k);
              const name = names[k] || humanize(k);
              return (
                <li key={k} className={clsx("flex items-center gap-1 rounded px-1 py-0.5 hover:bg-white/5", off && "opacity-60")}>
                  <label className="flex min-h-8 flex-1 cursor-pointer items-center gap-2">
                    <input
                      type="checkbox"
                      checked={!off}
                      disabled={!off && shown <= 1}
                      onChange={() => cols.toggle(k)}
                      className="h-3.5 w-3.5 accent-sky-500"
                    />
                    <span className="truncate">{name}</span>
                    {!off && onPage.size > 0 && !onPage.has(k) ? (
                      <span className="text-[10px] text-slate-500" title="This table does not draw this column right now">
                        (not shown now)
                      </span>
                    ) : null}
                  </label>
                  <button
                    type="button"
                    disabled={off || i <= 0}
                    onClick={() => cols.step(k, -1)}
                    aria-label={`Move ${name} up: one place left in the table`}
                    className="inline-flex h-7 w-7 items-center justify-center rounded hover:bg-white/10 disabled:opacity-30"
                  >
                    <ArrowUp size={12} aria-hidden />
                  </button>
                  <button
                    type="button"
                    disabled={off || i < 0 || i >= cols.order.length - 1}
                    onClick={() => cols.step(k, 1)}
                    aria-label={`Move ${name} down: one place right in the table`}
                    className="inline-flex h-7 w-7 items-center justify-center rounded hover:bg-white/10 disabled:opacity-30"
                  >
                    <ArrowDown size={12} aria-hidden />
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="mt-2 flex items-center justify-between gap-2 border-t border-white/10 px-1 pt-2">
            <button
              type="button"
              disabled={!cols.hidden.length}
              onClick={cols.showAll}
              className="min-h-7 rounded px-2 text-accentSky hover:bg-white/5 disabled:opacity-40"
            >
              Show all
            </button>
            <button
              type="button"
              disabled={!cols.moved}
              onClick={cols.reset}
              className="inline-flex min-h-7 items-center gap-1 rounded px-2 text-accentSky hover:bg-white/5 disabled:opacity-40"
            >
              <RotateCcw size={11} aria-hidden /> Reset columns
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

/**
 * "Drag a header to move a column", the Columns menu (show / hide / move) when the table passes its columns, and a
 * Reset button once a column was moved or hidden.
 */
export function ColumnHint<K extends string>({
  moved,
  onReset,
  cols,
  labels,
}: {
  moved: boolean;
  onReset: () => void;
  cols?: ColsOf<K>;
  /** Names for columns whose heading is empty or an icon. */
  labels?: Partial<Record<K, string>>;
}) {
  return (
    <div className="mb-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
      <span>Drag a column header to move it; drag its right edge to make it wider or narrower.</span>
      <NewTag id="table-column-widths" />
      {cols ? (
        <>
          <ColumnMenu cols={cols} labels={labels} />
          <NewTag id="table-columns-menu" link={false} />
        </>
      ) : null}
      {moved ? (
        <button
          type="button"
          onClick={onReset}
          className="inline-flex min-h-7 items-center gap-1 rounded px-1.5 text-accentSky hover:bg-white/5"
        >
          <RotateCcw size={11} aria-hidden /> Reset columns
        </button>
      ) : null}
    </div>
  );
}
