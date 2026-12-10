"use client";

/**
 * Column widths for every table in the app (display only; kept per browser).
 *
 * Drag the right edge of any column header to make that column wider or narrower. Double-click the edge
 * to put that column back. With the keyboard: Alt + Shift + ← / → while the focus is inside a table
 * narrows / widens that cell's column, Alt + Shift + 0 puts the whole table back.
 *
 * It is one component in the root layout instead of a hook in each of the ~70 table files: it listens on
 * the document, so a table added tomorrow gets it too. Nothing is added inside the tables. The widths
 * are applied with CSS rules written by this component, so React re-drawing a table does not lose them.
 * A table opts out with `data-no-resize`.
 */
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { RotateCcw } from "lucide-react";
import { headingText } from "@/components/ui/columnOrder";

/** How near the edge of a header cell the pointer must be, in pixels. */
const EDGE = 6;
const MIN_W = 36;
const MAX_W = 1200;
const KEY_STEP = 16;
const STORE = "table.widths.v1";

type Col = { w: number; natural: number };
type Saved = Record<string, Record<string, Col>>;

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
    /* private mode: the widths last until the page reloads */
  }
}

/** The header row of a table: the last row of its thead, else its first row when that row is all th. */
export function headRow(table: HTMLTableElement): HTMLTableRowElement | null {
  const head = table.tHead;
  if (head && head.rows.length) return head.rows[head.rows.length - 1];
  const first = table.rows[0];
  if (first && first.cells.length && Array.from(first.cells).every((c) => c.tagName === "TH")) return first;
  return null;
}

export function label(cell: Element, index: number): string {
  // Sort arrows and the "New" chip come and go; the column is still the same column.
  const text = headingText(cell).slice(0, 40);
  return text || `#${index}`;
}

/** A name for the table that stays the same between visits: the page plus its column headings. */
export function tableKey(table: HTMLTableElement, path: string): string | null {
  const row = headRow(table);
  if (!row) return null;
  const given = table.getAttribute("data-table-id");
  if (given) return `${path}|${given}`;
  const names = Array.from(row.cells).map((c, i) => label(c, i)).sort();
  return `${path}|${names.join("¦").slice(0, 300)}`;
}

export function resizable(table: HTMLTableElement | null): table is HTMLTableElement {
  return !!table && !table.hasAttribute("data-no-resize") && !table.closest("[data-no-resize]");
}

/** The header cell whose right edge the pointer is on (the cell itself, or the one to its left). */
function edgeCell(target: EventTarget | null, x: number): HTMLTableCellElement | null {
  const el = target instanceof Element ? target.closest("th, td") : null;
  if (!(el instanceof HTMLTableCellElement)) return null;
  const table = el.closest("table");
  if (!resizable(table)) return null;
  const row = headRow(table);
  if (!row || el.parentElement !== row) return null;
  const r = el.getBoundingClientRect();
  let cell: HTMLTableCellElement | null = null;
  if (r.right - x <= EDGE && r.right - x >= -1) cell = el;
  else if (x - r.left <= EDGE && el.previousElementSibling instanceof HTMLTableCellElement) cell = el.previousElementSibling;
  if (!cell || cell.colSpan > 1) return null;
  return cell;
}

let nextId = 1;

/**
 * A table wider or taller than its box scrolls inside it. Without a Tab stop a keyboard user cannot
 * scroll it, so the box becomes focusable (arrow keys then scroll it) and is named after its headings.
 */
function reachable(table: HTMLTableElement) {
  const box = table.parentElement;
  if (!box || box.hasAttribute("tabindex") || box === document.body) return;
  const scrolls = box.scrollWidth > box.clientWidth + 1 || box.scrollHeight > box.clientHeight + 1;
  if (!scrolls) return;
  const flow = getComputedStyle(box);
  if (!/(auto|scroll)/.test(`${flow.overflowX} ${flow.overflowY}`)) return;
  box.setAttribute("tabindex", "0");
  if (!box.hasAttribute("role")) box.setAttribute("role", "group");
  if (!box.hasAttribute("aria-label") && !box.hasAttribute("aria-labelledby")) {
    const row = headRow(table);
    const names = row ? Array.from(row.cells).map((c) => (c.textContent || "").trim()).filter(Boolean).slice(0, 3) : [];
    box.setAttribute("aria-label", `Table${names.length ? `: ${names.join(", ")}…` : ""}. Scrolls sideways.`);
  }
}

export function TableResizer() {
  const pathname = usePathname() ?? "/";
  const path = pathname.replace(/\/+$/, "") || "/";
  const all = useRef<Saved>({});
  const styleEl = useRef<HTMLStyleElement | null>(null);
  const [reset, setReset] = useState<{ key: string; top: number; left: number } | null>(null);
  const [said, setSaid] = useState("");

  useEffect(() => {
    all.current = readAll();
    const style = document.createElement("style");
    style.setAttribute("data-table-widths", "");
    document.head.appendChild(style);
    styleEl.current = style;

    /** Write the CSS rules for every table on the page that has saved widths. */
    const apply = () => {
      const rules: string[] = [];
      const hasAny = Object.keys(all.current).some((k) => k.startsWith(`${path}|`));
      const tables = document.querySelectorAll("table");
      tables.forEach(reachable);
      if (hasAny) {
        tables.forEach((table) => {
          if (!resizable(table)) return;
          const key = tableKey(table, path);
          const saved = key ? all.current[key] : undefined;
          if (!saved || !Object.keys(saved).length) {
            table.removeAttribute("data-rz-on");
            return;
          }
          if (!table.dataset.rz) table.dataset.rz = String(nextId++);
          table.setAttribute("data-rz-on", "");
          const row = headRow(table);
          if (!row) return;
          let at = 0;
          Array.from(row.cells).forEach((cell, i) => {
            at += 1;
            const col = saved[label(cell, i)];
            if (col && cell.colSpan === 1) {
              const sel = `table[data-rz="${table.dataset.rz}"] > * > tr > :nth-child(${at}):not([colspan])`;
              const clip = col.w < col.natural - 1 ? "overflow:hidden;text-overflow:ellipsis;" : "";
              rules.push(`${sel}{width:${col.w}px;min-width:${col.w}px;max-width:${col.w}px;${clip}}`);
            }
            at += cell.colSpan - 1;
          });
        });
      }
      const css = rules.join("\n");
      if (style.textContent !== css) style.textContent = css;
    };

    let timer: ReturnType<typeof setTimeout> | null = null;
    const later = () => {
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        apply();
      }, 250);
    };
    apply();
    // Tables are re-drawn as data arrives and columns are moved; the rules follow.
    const watch = new MutationObserver(later);
    watch.observe(document.body, { childList: true, subtree: true });

    const save = (key: string, name: string, col: Col | null) => {
      const table = { ...(all.current[key] ?? {}) };
      if (col) table[name] = col;
      else delete table[name];
      if (Object.keys(table).length) all.current[key] = table;
      else delete all.current[key];
      writeAll(all.current);
      apply();
    };

    const indexOf = (cell: HTMLTableCellElement) => Array.from(cell.parentElement?.children ?? []).indexOf(cell);

    // --- dragging a header's edge -------------------------------------------------------------------
    let drag: { cell: HTMLTableCellElement; key: string; name: string; startX: number; startW: number; natural: number; w: number } | null = null;
    let hot: HTMLTableCellElement | null = null;
    let swallow = 0;

    const setHot = (cell: HTMLTableCellElement | null) => {
      if (hot === cell) return;
      hot?.removeAttribute("data-rz-edge");
      hot = cell;
      hot?.setAttribute("data-rz-edge", "");
    };

    const onMove = (e: PointerEvent) => {
      if (drag) {
        const w = Math.round(Math.min(MAX_W, Math.max(MIN_W, drag.startW + (e.clientX - drag.startX))));
        if (w !== drag.w) {
          drag.w = w;
          all.current[drag.key] = { ...(all.current[drag.key] ?? {}), [drag.name]: { w, natural: drag.natural } };
          apply();
        }
        e.preventDefault();
        return;
      }
      if (e.pointerType === "touch") return;
      setHot(edgeCell(e.target, e.clientX));
    };

    const onDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const cell = edgeCell(e.target, e.clientX);
      if (!cell) return;
      const table = cell.closest("table") as HTMLTableElement;
      const key = tableKey(table, path);
      if (!key) return;
      const name = label(cell, indexOf(cell));
      const startW = cell.getBoundingClientRect().width;
      const before = all.current[key]?.[name];
      drag = { cell, key, name, startX: e.clientX, startW, natural: before?.natural ?? startW, w: Math.round(startW) };
      document.documentElement.setAttribute("data-rz-drag", "");
      setHot(cell);
      e.preventDefault();
      e.stopPropagation();
    };

    const onUp = () => {
      if (!drag) return;
      const done = drag;
      drag = null;
      document.documentElement.removeAttribute("data-rz-drag");
      writeAll(all.current);
      // The click that ends a drag must not sort the column.
      swallow = Date.now() + 350;
      if (Math.abs(done.w - Math.round(done.startW)) > 0) setSaid(`${done.name} column ${done.w} pixels wide`);
    };

    // A header that can be dragged to another place must not start that drag from its edge.
    const onMouseDown = (e: MouseEvent) => {
      if (e.button === 0 && edgeCell(e.target, e.clientX)) e.preventDefault();
    };
    const onDragStart = (e: DragEvent) => {
      if (drag) e.preventDefault();
    };
    const onClick = (e: MouseEvent) => {
      if (Date.now() < swallow || edgeCell(e.target, e.clientX)) {
        e.stopPropagation();
        e.preventDefault();
      }
    };
    const onDouble = (e: MouseEvent) => {
      const cell = edgeCell(e.target, e.clientX);
      if (!cell) return;
      const key = tableKey(cell.closest("table") as HTMLTableElement, path);
      if (!key) return;
      e.stopPropagation();
      e.preventDefault();
      const name = label(cell, indexOf(cell));
      save(key, name, null);
      setSaid(`${name} column back to its own width`);
    };

    // --- the keyboard way ---------------------------------------------------------------------------
    const onKey = (e: KeyboardEvent) => {
      if (!e.altKey || !e.shiftKey) return;
      const left = e.key === "ArrowLeft";
      const right = e.key === "ArrowRight";
      const zero = e.code === "Digit0";
      if (!left && !right && !zero) return;
      const at = document.activeElement instanceof Element ? document.activeElement.closest("th, td") : null;
      if (!(at instanceof HTMLTableCellElement)) return;
      const table = at.closest("table");
      if (!resizable(table)) return;
      const row = headRow(table);
      const key = tableKey(table, path);
      if (!row || !key) return;
      e.preventDefault();
      if (zero) {
        delete all.current[key];
        writeAll(all.current);
        apply();
        setSaid("Column widths back to normal");
        return;
      }
      const head = row.cells[indexOf(at)] as HTMLTableCellElement | undefined;
      if (!head || head.colSpan > 1) return;
      const name = label(head, indexOf(head));
      const now = head.getBoundingClientRect().width;
      const before = all.current[key]?.[name];
      const w = Math.round(Math.min(MAX_W, Math.max(MIN_W, now + (right ? KEY_STEP : -KEY_STEP))));
      save(key, name, { w, natural: before?.natural ?? now });
      setSaid(`${name} column ${w} pixels wide`);
    };

    // --- "Reset widths" shown over a table that has its own widths -----------------------------------
    const onOver = (e: PointerEvent) => {
      if (drag) return;
      const table = e.target instanceof Element ? e.target.closest("table[data-rz-on]") : null;
      if (!(table instanceof HTMLTableElement)) {
        if (!(e.target instanceof Element && e.target.closest("[data-rz-reset]"))) setReset(null);
        return;
      }
      const key = tableKey(table, path);
      if (!key) return;
      const r = table.getBoundingClientRect();
      const box = (table.parentElement ?? table).getBoundingClientRect();
      const top = Math.max(4, r.top - 30);
      const left = Math.min(window.innerWidth - 150, Math.max(box.left, Math.min(r.right, box.right) - 140));
      setReset((cur) => (cur && cur.key === key && cur.top === top && cur.left === left ? cur : { key, top, left }));
    };

    document.addEventListener("pointermove", onMove, true);
    document.addEventListener("pointerdown", onDown, true);
    document.addEventListener("pointerup", onUp, true);
    document.addEventListener("pointercancel", onUp, true);
    document.addEventListener("mousedown", onMouseDown, true);
    document.addEventListener("dragstart", onDragStart, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("dblclick", onDouble, true);
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerover", onOver);
    return () => {
      watch.disconnect();
      if (timer) clearTimeout(timer);
      document.removeEventListener("pointermove", onMove, true);
      document.removeEventListener("pointerdown", onDown, true);
      document.removeEventListener("pointerup", onUp, true);
      document.removeEventListener("pointercancel", onUp, true);
      document.removeEventListener("mousedown", onMouseDown, true);
      document.removeEventListener("dragstart", onDragStart, true);
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("dblclick", onDouble, true);
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerover", onOver);
      document.documentElement.removeAttribute("data-rz-drag");
      style.remove();
    };
  }, [path]);

  const resetTable = () => {
    if (!reset) return;
    delete all.current[reset.key];
    writeAll(all.current);
    if (styleEl.current) styleEl.current.textContent = "";
    document.querySelectorAll("table[data-rz-on]").forEach((t) => t.removeAttribute("data-rz-on"));
    // Other tables on the page keep theirs: the watcher writes their rules again.
    document.body.appendChild(document.createComment("widths")).remove();
    setReset(null);
    setSaid("Column widths back to normal");
  };

  return (
    <>
      <span aria-live="polite" className="sr-only">
        {said}
      </span>
      {reset ? (
        <button
          type="button"
          data-rz-reset
          onClick={resetTable}
          style={{ position: "fixed", top: reset.top, left: reset.left, zIndex: 60 }}
          className="inline-flex h-7 items-center gap-1 rounded-full border border-border bg-surface px-2.5 text-[11px] font-medium text-accentSky shadow-pop hover:bg-surface2"
          title="Put this table's columns back to their own widths"
        >
          <RotateCcw size={11} aria-hidden /> Reset column widths
        </button>
      ) : null}
    </>
  );
}
