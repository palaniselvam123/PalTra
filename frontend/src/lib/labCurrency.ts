import { money } from "@/lib/format";

/** The Strategy lab shows NSE runs in rupees on IST and US runs in dollars on New York time. The run on screen sets
 * this while the lab renders (one lab on a page), so every table and tile below it reads the same. */
let usd = false;

export function setLabMarket(market: string | null | undefined): void {
  usd = market === "US";
}

export function labIsUs(): boolean {
  return usd;
}

const USD = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** `money` in the run's currency. */
export function labMoney(value: number | null | undefined, withSign = false): string {
  if (!usd) return money(value, withSign);
  if (value === null || value === undefined) return "—";
  const sign = withSign && value > 0 ? "+" : "";
  return `${sign}${value < 0 ? "-" : ""}$${USD.format(Math.abs(value))}`;
}

/** HH:MM of an epoch second on the run's clock (IST, or New York for a US run). */
export function labTime(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString("en-IN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: usd ? "America/New_York" : "Asia/Kolkata",
  });
}

/** An "Enter between" time (NSE clock) as the run reads it: a US run moves it by the gap between the opens. */
export function labEntryTime(nse: string): string {
  if (!usd) return nse;
  if (nse === "15:30") return "16:00";
  const [h, m] = nse.split(":").map(Number);
  const t = h * 60 + m + 15;
  return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`;
}
