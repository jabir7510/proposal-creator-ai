import { useId } from "react";

import {
  CONVERSION_RATE_LABEL,
  DISPLAY_CURRENCIES,
  setDisplayCurrency,
  useMoney,
  type DisplayCurrency,
} from "./money";

export function CurrencySelect() {
  const { display } = useMoney();
  const id = useId();
  return (
    <div className="currency-pref">
      <label htmlFor={id}>Currency</label>
      <select
        id={id}
        value={display}
        onChange={(e) => setDisplayCurrency(e.target.value as DisplayCurrency)}
      >
        {DISPLAY_CURRENCIES.map((c) => (
          <option key={c}>{c}</option>
        ))}
      </select>
    </div>
  );
}

/** Shown only while amounts in `currency` are being converted. */
export function ConversionNote({ currency = "USD" }: { currency?: string }) {
  const { isConverted } = useMoney();
  if (!isConverted(currency)) return null;
  return (
    <p className="muted small">
      USD amounts are converted for display at {CONVERSION_RATE_LABEL}. Proposal documents remain in
      USD.
    </p>
  );
}

/** Read-only converted value beside an input that takes `currency`; nothing if not converting. */
export function ConvertedHint({ value, currency }: { value: string; currency: string }) {
  const { format, isConverted } = useMoney();
  if (!isConverted(currency)) return null;
  const converted = format(value, currency);
  if (converted === "—") return null;
  return <span className="muted small"> ≈ {converted}</span>;
}
