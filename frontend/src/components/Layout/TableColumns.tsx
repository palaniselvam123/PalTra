"use client";

/**
 * Show or hide columns on every table in the app (display only; kept per browser; owner's request: customise the
 * columns of all tables).
 *
 * Tables whose columns can be moved (their header cells carry `data-col` from `useColumnOrder`: the blotter, the
 * Backtests tables, the Scalp scans) have their own Columns menu above them, which also moves columns. This covers every
 * other table: hover it and press "Columns" (or Alt + Shift + C while the focus is inside it), then tick the columns to
 * show. Like the column widths (TableResizer), it is one component in the root layout that listens on the document, and
 * the hidden columns are CSS rules it writes, so React re-drawing a table keeps them and nothing is added inside the
 * tables. A table opts out with `data-no-resize`; a table whose heading row has a cell spanning two columns is left as is.
 */
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Columns3, X } from "lucide-react";
import { headRow, label, resizable, tableKey } from "./TableResizer";

const STORE = "table.hidden.v1";

type Saved = Record<string, string[]>;
type Menu = { key: string; table: HTMLTableElement; top: number; left: number; names: string[] };

function readAll(): Saved {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE) || "{}");
    return raw && typeof raw === "object" ? (raw as Saved) : {};
  } catch {
    return {};
  }
}

function writeAll(all: Saved) {
  try {
    localStorage.setItem(STORE, JSON.stringify(all));
  } catch {
    /* private mode: the choice lasts until the page reloads */
  }
}

/** The table's column names, or null when this chooser leaves it alone. */
function columnsOf(table: HTMLTableElement | null): string[] | null {
  if (!resizable(table)) return null;
  const row = headRow(table);
  if (!row || row.cells.length < 2) return null;
  const cells = Array.from(row.cells);
  // Movable tables have their own menu; a heading spanning columns would hide the wrong cells.
  if (cells.some((c) => c.colSpan > 1 || c.hasAttribute("data-col"))) return null;
  return cells.map((c, i) => label(c, i));
}

let nextId = 1;

export function TableColumns() {
  const pathname = usePathname() ?? "/";
  const path = pathname.replace(/\/+$/, "") || "/";
  const all = useRef<Saved>({});
  const [hover, setHover] = useState<{ key: string; table: HTMLTableElement; top: number; left: number } | null>(null);
  const [menu, setMenu] = useState<Menu | null>(null);
  const [hidden, setHidden] = useState<string[]>([]);
  const [said, setSaid] = useState("");
  const applyRef = useRef<() => void>(() => {});

  useEffect(() => {
    all.current = readAll();
    const style = document.createElement("style");
    style.setAttribute("data-table-hidden", "");
    document.head.appendChild(style);

    const apply = () => {
      const rules: string[] = [];
      const has = Object.keys(all.current).some((k) => k.startsWith(`${path}|`));
      if (has) {
        document.querySelectorAll("table").forEach((table) => {
          const names = columnsOf(table);
          const key = names ? tableKey(table, path) : null;
          const off = key ? all.current[key] : undefined;
          if (!names || !off || !off.length) {
            table.removeAttribute("data-colh");
            return;
          }
          if (!table.dataset.colh) table.dataset.colh = String(nextId++);
          const count = names.length;
          names.forEach((name, i) => {
            if (!off.includes(name)) return;
            // Only rows with as many cells as the heading row: a message or subtotal row spanning columns stays whole.
            rules.push(
              `table[data-colh="${table.dataset.colh}"] > * > tr:has(> :nth-child(${count}):last-child) > :nth-child(${i + 1}){display:none !important}`
            );
          });
        });
      }
      const css = rules.join("\n");
      if (style.textContent !== css) style.textContent = css;
    };
    applyRef.current = apply;

    let timer: ReturnType<typeof setTimeout> | null = null;
    const later = () => {
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        apply();
      }, 250);
    };
    apply();
    const watch = new MutationObserver(later);
    watch.observe(document.body, { childList: true, subtree: true });

    const place = (table: HTMLTableElement) => {
      const r = table.getBoundingClientRect();
      const box = (table.parentElement ?? table).getBoundingClientRect();
      const right = Math.min(r.right, box.right);
      // Left of the "Reset column widths" button when that one shows (TableResizer puts it 140 px from the right).
      const offset = table.hasAttribute("data-rz-on") ? 250 : 112;
      return {
        top: Math.max(4, r.top - 30),
        left: Math.min(window.innerWidth - 120, Math.max(box.left, right - offset)),
      };
    };

    // Leaving the table hides the button a moment later, so the pointer can cross the gap to it.
    let leave: ReturnType<typeof setTimeout> | null = null;
    const stay = () => {
      if (leave) clearTimeout(leave);
      leave = null;
    };
    const onOver = (e: PointerEvent) => {
      const target = e.target instanceof Element ? e.target : null;
      if (target?.closest("[data-colh-ui]")) {
        stay();
        return;
      }
      const table = target?.closest("table") as HTMLTableElement | null;
      const names = columnsOf(table);
      const key = names && table ? tableKey(table, path) : null;
      if (!table || !key) {
        if (!leave) leave = setTimeout(() => {
          leave = null;
          setHover(null);
        }, 450);
        return;
      }
      stay();
      const at = place(table);
      setHover((cur) => (cur && cur.key === key && cur.top === at.top && cur.left === at.left ? cur : { key, table, ...at }));
    };

    const onKey = (e: KeyboardEvent) => {
      if (!e.altKey || !e.shiftKey || e.code !== "KeyC") return;
      const table = document.activeElement instanceof Element ? (document.activeElement.closest("table") ?? document.activeElement.querySelector("table")) : null;
      const names = columnsOf(table as HTMLTableElement | null);
      const key = names && table ? tableKey(table as HTMLTableElement, path) : null;
      if (!names || !key || !table) return;
      e.preventDefault();
      const at = place(table as HTMLTableElement);
      setMenu({ key, table: table as HTMLTableElement, top: at.top + 30, left: Math.min(window.innerWidth - 300, at.left), names });
      setHidden(all.current[key] ?? []);
    };

    document.addEventListener("pointerover", onOver);
    document.addEventListener("keydown", onKey);
    return () => {
      watch.disconnect();
      if (timer) clearTimeout(timer);
      stay();
      document.removeEventListener("pointerover", onOver);
      document.removeEventListener("keydown", onKey);
      style.remove();
    };
  }, [path]);

  useEffect(() => {
    if (!menu) return;
    const away = (e: PointerEvent) => {
      if (!(e.target instanceof Element && e.target.closest("[data-colh-ui]"))) setMenu(null);
    };
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenu(null);
    };
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("keydown", esc);
    };
  }, [menu]);

  const openMenu = () => {
    if (!hover) return;
    const names = columnsOf(hover.table);
    if (!names) return;
    setMenu({ key: hover.key, table: hover.table, top: hover.top + 30, left: Math.min(window.innerWidth - 300, hover.left), names });
    setHidden(all.current[hover.key] ?? []);
  };

  const save = (key: string, next: string[]) => {
    if (next.length) all.current[key] = next;
    else delete all.current[key];
    writeAll(all.current);
    setHidden(next);
    applyRef.current();
  };

  const toggle = (name: string) => {
    if (!menu) return;
    const off = hidden.includes(name);
    if (!off && menu.names.length - hidden.length <= 1) return; // never the last column
    save(menu.key, off ? hidden.filter((h) => h !== name) : [...hidden, name]);
    setSaid(`${name} column ${off ? "shown" : "hidden"}`);
  };

  const count = hover ? (all.current[hover.key] ?? []).length : 0;
  return (
    <>
      <span aria-live="polite" className="sr-only">
        {said}
      </span>
      {hover && !menu ? (
        <button
          type="button"
          data-colh-ui
          onClick={openMenu}
          style={{ position: "fixed", top: hover.top, left: hover.left, zIndex: 60 }}
          className="inline-flex h-7 items-center gap-1 rounded-full border border-border bg-surface px-2.5 text-[11px] font-medium text-accentSky shadow-pop hover:bg-surface2"
          title="Choose which columns this table shows (Alt + Shift + C)"
        >
          <Columns3 size={11} aria-hidden /> Columns{count ? ` (${count} hidden)` : ""}
        </button>
      ) : null}
      {menu ? (
        <div
          data-colh-ui
          role="dialog"
          aria-label="Columns of this table"
          style={{ position: "fixed", top: Math.min(menu.top, window.innerHeight - 200), left: Math.max(8, menu.left), zIndex: 61 }}
          className="w-72 rounded-lg border border-border bg-surface p-2 text-xs text-slate-200 shadow-pop"
        >
          <div className="mb-1 flex items-center justify-between gap-2 px-1">
            <span className="font-semibold uppercase tracking-wider text-slate-400">Columns</span>
            <button
              type="button"
              onClick={() => setMenu(null)}
              aria-label="Close the columns menu"
              className="inline-flex h-7 w-7 items-center justify-center rounded hover:bg-white/5"
            >
              <X size={13} aria-hidden />
            </button>
          </div>
          <p className="mb-1.5 px-1 text-[11px] text-slate-400">Tick to show, untick to hide. Kept in this browser.</p>
          <ul className="max-h-80 space-y-0.5 overflow-y-auto pr-1">
            {menu.names.map((name, i) => {
              const off = hidden.includes(name);
              return (
                <li key={`${name}-${i}`} className={off ? "opacity-60" : undefined}>
                  <label className="flex min-h-8 cursor-pointer items-center gap-2 rounded px-1 hover:bg-white/5">
                    <input
                      type="checkbox"
                      checked={!off}
                      disabled={!off && menu.names.length - hidden.length <= 1}
                      onChange={() => toggle(name)}
                      className="h-3.5 w-3.5 accent-sky-500"
                    />
                    <span className="truncate">{name.startsWith("#") ? `Column ${i + 1}` : name}</span>
                  </label>
                </li>
              );
            })}
          </ul>
          <div className="mt-2 flex items-center justify-between gap-2 border-t border-white/10 px-1 pt-2">
            <button
              type="button"
              disabled={!hidden.length}
              onClick={() => {
                save(menu.key, []);
                setSaid("All columns shown");
              }}
              className="min-h-7 rounded px-2 text-accentSky hover:bg-white/5 disabled:opacity-40"
            >
              Show all
            </button>
            <span className="text-[10px] text-slate-500">Move columns on tables that say &quot;Drag a column header&quot;.</span>
          </div>
        </div>
      ) : null}
    </>
  );
}
