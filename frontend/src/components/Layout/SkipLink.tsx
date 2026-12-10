"use client";

/** "Skip to the page" for keyboard and screen-reader users: the first Tab stop on every page. */
export function SkipLink() {
  const go = (e: React.MouseEvent) => {
    const main = document.querySelector<HTMLElement>("main");
    if (!main) return;
    e.preventDefault();
    if (!main.hasAttribute("tabindex")) main.setAttribute("tabindex", "-1");
    main.focus({ preventScroll: true });
    main.scrollIntoView({ block: "start" });
  };
  return (
    <a href="#main" className="skip-link" onClick={go}>
      Skip to the page
    </a>
  );
}
