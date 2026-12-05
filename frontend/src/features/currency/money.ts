import { useSyncExternalStore } from "react";

/** Display preference only: stored values and API requests are never converted. */
export type DisplayCurrency = "USD" | "INR";
export const DISPLAY_CURRENCIES: DisplayCurrency[] = ["USD", "INR"];

const USD_TO_INR = 95n; // the only place that knows the rate
const STORAGE_KEY = "display-currency";
const DECIMAL = /^\s*([+-]?)(\d+)(?:\.(\d*))?\s*$/;

export const CONVERSION_RATE_LABEL = `₹${USD_TO_INR} = $1`;

/** Exact USD -> INR on a decimal string (integer arithmetic, so no floating-point drift). */
function usdToInr(sign: string, whole: string, fraction: string): string {
  const digits = (BigInt(whole + fraction) * USD_TO_INR)
    .toString()
    .padStart(fraction.length + 1, "0");
  const point = digits.length - fraction.length;
  return `${sign}${digits.slice(0, point)}${fraction ? `.${digits.slice(point)}` : ""}`;
}

/** The currency an amount stored in `currency` is shown in. */
export function shownCurrency(currency: string, display: DisplayCurrency): string {
  return currency === "USD" ? display : currency;
}

/**
 * Decimals arrive as strings; null money means "commercial estimate pending" and shows a dash.
 * Only USD amounts are converted; any other currency is shown unchanged.
 */
export function formatMoney(
  value: string | null | undefined,
  currency: string,
  display: DisplayCurrency = "USD",
): string {
  const match = value === null || value === undefined ? null : DECIMAL.exec(value);
  if (!match) return "—";
  const [, sign = "", whole = "", fraction = ""] = match;
  const target = shownCurrency(currency, display);
  const amount =
    target === currency
      ? `${sign}${whole}${fraction ? `.${fraction}` : ""}`
      : usdToInr(sign, whole, fraction);
  return new Intl.NumberFormat(target === "INR" ? "en-IN" : undefined, {
    style: "currency",
    currency: target,
  }).format(amount as Intl.StringNumericLiteral); // a string is formatted exactly
}

const listeners = new Set<() => void>();
let selected: DisplayCurrency | null = null;

function readStored(): DisplayCurrency {
  try {
    return localStorage.getItem(STORAGE_KEY) === "INR" ? "INR" : "USD";
  } catch {
    return "USD"; // storage blocked: the choice lasts until the page is closed
  }
}

const getSnapshot = () => (selected ??= readStored());

export function setDisplayCurrency(next: DisplayCurrency) {
  selected = next;
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch {
    // storage blocked or full: keep the in-memory choice
  }
  listeners.forEach((notify) => notify());
}

function subscribe(notify: () => void) {
  const fromOtherTab = (e: StorageEvent) => {
    if (e.key !== STORAGE_KEY && e.key !== null) return;
    selected = null;
    notify();
  };
  listeners.add(notify);
  window.addEventListener("storage", fromOtherTab);
  return () => {
    listeners.delete(notify);
    window.removeEventListener("storage", fromOtherTab);
  };
}

/** Components format money through this hook, so they re-render when the preference changes. */
export function useMoney() {
  const display = useSyncExternalStore(subscribe, getSnapshot);
  return {
    display,
    format: (value: string | null | undefined, currency: string) =>
      formatMoney(value, currency, display),
    shown: (currency: string) => shownCurrency(currency, display),
    isConverted: (currency: string) => shownCurrency(currency, display) !== currency,
  };
}
