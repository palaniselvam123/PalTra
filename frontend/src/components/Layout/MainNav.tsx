"use client";

/**
 * The app's menu, shared by every page (the desk pages' Navbar and the SMA terminal's own bar).
 *
 * Fifteen links in one row ran off the right edge at ordinary laptop widths with nothing to show there
 * were more. The pages used every day stay in the bar; the rest sit in three named menus (Markets, ORB
 * desk, Help). On a phone or tablet the bar shows the everyday pages and a Menu button that opens the
 * whole list as a side menu.
 */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import clsx from "clsx";
import { ChevronDown, Menu, X } from "lucide-react";
import { MAIN_PAGES, MENU_GROUPS, isActive, type SiteGroup, type SitePage } from "@/lib/siteMap";
import { useUnseenCount } from "@/components/WhatsNew/useWhatsNew";
import { NewTag } from "@/components/ui/NewTag";

/** How many new features have not been seen yet (nothing shown at 0). */
export function NewCount({ className }: { className?: string }) {
  const count = useUnseenCount();
  if (!count) return null;
  return (
    <span
      className={clsx(
        "inline-flex min-w-4 items-center justify-center rounded-full bg-[#f59e0b] px-1 text-[10px] font-bold leading-4 text-[#1a1203]",
        className
      )}
      title={`${count} new feature${count === 1 ? "" : "s"} you have not seen yet`}
    >
      {count}
      <span className="sr-only"> new</span>
    </span>
  );
}

type LinkKind = "soft" | "hard";

/** A page link. "hard" loads the page afresh (the terminal's bar: its pages are separate exports). */
function PageLink({
  page,
  kind,
  className,
  children,
  onClick,
  current,
}: {
  page: SitePage;
  kind: LinkKind;
  className?: string;
  children: ReactNode;
  onClick?: () => void;
  current: boolean;
}) {
  const aria = current ? ("page" as const) : undefined;
  if (kind === "hard") {
    return (
      <a href={page.href === "/" ? "/" : `${page.href}/`} aria-current={aria} className={className} onClick={onClick}>
        {children}
      </a>
    );
  }
  return (
    <Link href={page.href} prefetch={false} aria-current={aria} className={className} onClick={onClick}>
      {children}
    </Link>
  );
}

const BAR_LINK =
  "flex min-h-11 shrink-0 items-center gap-1.5 self-stretch whitespace-nowrap border-b-2 px-2 text-sm font-medium tracking-normal transition-colors";
const BAR_ON = "border-sky-400 text-slate-100";
const BAR_OFF = "border-transparent text-slate-400 hover:text-slate-100";

/** One named menu in the bar: a button that opens a short list of pages under it. */
function GroupMenu({ group, kind, pathname }: { group: SiteGroup; kind: LinkKind; pathname: string | null }) {
  const [open, setOpen] = useState(false);
  const [box, setBox] = useState<{ top: number; left: number } | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const inGroup = group.pages.some((p) => isActive(pathname, p.href));

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      const t = e.target as Node;
      if (button.current?.contains(t) || panel.current?.contains(t)) return;
      setOpen(false);
    };
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    const away = () => setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", key);
    window.addEventListener("resize", away);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", key);
      window.removeEventListener("resize", away);
    };
  }, [open]);

  const toggle = () => {
    if (open) return setOpen(false);
    const r = button.current?.getBoundingClientRect();
    if (r) setBox({ top: r.bottom + 4, left: Math.max(8, Math.min(r.left, window.innerWidth - 328)) });
    setOpen(true);
  };

  /** Arrow keys walk the list; Tab past either end closes it. */
  const onPanelKey = (e: React.KeyboardEvent) => {
    const links = Array.from(panel.current?.querySelectorAll<HTMLAnchorElement>("a") ?? []);
    const at = links.indexOf(document.activeElement as HTMLAnchorElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = e.key === "ArrowDown" ? (at + 1) % links.length : (at - 1 + links.length) % links.length;
      links[next]?.focus();
    } else if (e.key === "Home" || e.key === "End") {
      e.preventDefault();
      links[e.key === "Home" ? 0 : links.length - 1]?.focus();
    } else if (e.key === "Tab") {
      setOpen(false);
      button.current?.focus();
    }
  };

  return (
    <>
      <button
        ref={button}
        type="button"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={toggle}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            if (!open) toggle();
            requestAnimationFrame(() => panel.current?.querySelector<HTMLAnchorElement>("a")?.focus());
          }
        }}
        className={clsx(BAR_LINK, inGroup || open ? BAR_ON : BAR_OFF)}
      >
        {group.label}
        {group.id === "help" ? <NewCount /> : null}
        <ChevronDown size={14} aria-hidden className={clsx("transition-transform", open && "rotate-180")} />
      </button>
      {open && box
        ? createPortal(
            <div
              ref={panel}
              id={id}
              onKeyDown={onPanelKey}
              style={{ position: "fixed", top: box.top, left: box.left, zIndex: 80 }}
              className="w-80 overflow-hidden rounded-card border border-border bg-surface p-1.5 shadow-pop"
            >
              <p className="px-2.5 pb-1 pt-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{group.about}</p>
              <ul>
                {group.pages.map((p) => {
                  const on = isActive(pathname, p.href);
                  const Icon = p.icon;
                  return (
                    <li key={p.href}>
                      <PageLink
                        page={p}
                        kind={kind}
                        current={on}
                        onClick={() => setOpen(false)}
                        className={clsx(
                          "flex items-start gap-2.5 rounded-md px-2.5 py-2 transition-colors",
                          on ? "bg-accentSky/10" : "hover:bg-white/[0.05]"
                        )}
                      >
                        <Icon size={16} aria-hidden className={clsx("mt-0.5 shrink-0", on ? "text-accentSky" : "text-slate-400")} />
                        <span className="min-w-0">
                          <span className={clsx("flex items-center gap-1.5 text-sm font-medium", on ? "text-accentSky" : "text-slate-100")}>
                            {p.label}
                            {p.href === "/whats-new" ? <NewCount /> : null}
                            {p.href === "/site-map" ? <NewTag id="menu-groups" link={false} /> : null}
                          </span>
                          <span className="block text-xs leading-snug text-slate-400">{p.about}</span>
                        </span>
                      </PageLink>
                    </li>
                  );
                })}
              </ul>
            </div>,
            document.body
          )
        : null}
    </>
  );
}

/** The menu on a wide screen: the everyday pages, then the three named menus. */
export function DeskNav({ kind = "soft", className }: { kind?: LinkKind; className?: string }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Pages" className={clsx("min-w-0 items-center gap-1 self-stretch 2xl:gap-3", className)}>
      {MAIN_PAGES.map((p) => {
        const on = isActive(pathname, p.href);
        return (
          <PageLink key={p.href} page={p} kind={kind} current={on} className={clsx(BAR_LINK, on ? BAR_ON : BAR_OFF)}>
            {p.label}
          </PageLink>
        );
      })}
      <span aria-hidden className="mx-1 h-4 w-px shrink-0 bg-border" />
      {MENU_GROUPS.map((g) => (
        <GroupMenu key={g.id} group={g} kind={kind} pathname={pathname} />
      ))}
    </nav>
  );
}

/** The whole menu as a side panel, for phones and tablets. */
function SideMenu({ kind, pathname, onClose }: { kind: LinkKind; pathname: string | null; onClose: () => void }) {
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    const scroll = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    panel.current?.querySelector<HTMLElement>("button")?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") return onClose();
      if (e.key !== "Tab") return;
      // Keep Tab inside the menu while it is open.
      const items = Array.from(panel.current?.querySelectorAll<HTMLElement>("a, button") ?? []);
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", key);
      document.body.style.overflow = scroll;
      before?.focus?.();
    };
  }, [onClose]);

  const row = (p: SitePage) => {
    const on = isActive(pathname, p.href);
    const Icon = p.icon;
    return (
      <li key={p.href}>
        <PageLink
          page={p}
          kind={kind}
          current={on}
          onClick={onClose}
          className={clsx(
            "flex min-h-11 items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
            on ? "bg-accentSky/10 text-accentSky" : "text-slate-200 hover:bg-white/[0.05]"
          )}
        >
          <Icon size={17} aria-hidden className={on ? "text-accentSky" : "text-slate-400"} />
          <span className="flex-1">{p.label}</span>
          {p.href === "/whats-new" ? <NewCount /> : null}
        </PageLink>
      </li>
    );
  };

  return createPortal(
    <div className="fixed inset-0 z-[90]">
      <div className="absolute inset-0 bg-black/50" onClick={onClose} aria-hidden />
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label="All pages"
        className="side-menu absolute inset-y-0 left-0 flex w-72 max-w-[85vw] flex-col border-r border-border bg-surface shadow-pop"
      >
        <div className="flex items-center justify-between border-b border-border px-3 py-2">
          <span className="text-sm font-semibold text-slate-100">Menu</span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close the menu"
            className="grid h-10 w-10 place-items-center rounded-md text-slate-300 hover:bg-white/[0.05]"
          >
            <X size={18} aria-hidden />
          </button>
        </div>
        <nav aria-label="All pages" className="flex-1 overflow-y-auto p-2">
          <ul>{MAIN_PAGES.map(row)}</ul>
          {MENU_GROUPS.map((g) => (
            <div key={g.id} className="mt-3 border-t border-border pt-3">
              <p className="px-3 pb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{g.label}</p>
              <ul>{g.pages.map(row)}</ul>
            </div>
          ))}
        </nav>
      </div>
    </div>,
    document.body
  );
}

/**
 * The menu on a phone or tablet: a Menu button (opens the side menu with every page) and the everyday
 * pages in a row that scrolls sideways.
 */
export function PhoneNav({ kind = "soft", className }: { kind?: LinkKind; className?: string }) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const elsewhere = !MAIN_PAGES.some((p) => isActive(pathname, p.href));
  return (
    <nav aria-label="Pages" className={clsx("items-stretch gap-1", className)}>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className={clsx(BAR_LINK, "px-2.5", elsewhere ? BAR_ON : "border-transparent text-slate-200 hover:bg-white/[0.05]")}
      >
        <Menu size={16} aria-hidden />
        Menu
        <NewCount />
      </button>
      <span aria-hidden className="my-3 w-px shrink-0 bg-border" />
      <div className="flex min-w-0 flex-1 gap-1 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {MAIN_PAGES.map((p) => {
          const on = isActive(pathname, p.href);
          const Icon = p.icon;
          return (
            <PageLink
              key={p.href}
              page={p}
              kind={kind}
              current={on}
              className={clsx(BAR_LINK, "px-2.5", on ? BAR_ON : "border-transparent text-slate-300 hover:bg-white/[0.05] hover:text-slate-100")}
            >
              <Icon size={14} aria-hidden />
              {p.label}
            </PageLink>
          );
        })}
      </div>
      {open ? <SideMenu kind={kind} pathname={pathname} onClose={close} /> : null}
    </nav>
  );
}
