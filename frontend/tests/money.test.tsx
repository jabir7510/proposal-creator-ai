import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConvertedHint, CurrencySelect } from "../src/features/currency/CurrencyControls";
import { formatMoney, setDisplayCurrency } from "../src/features/currency/money";
import { EstimateSummary } from "../src/features/proposal/ProposalSections";
import type { Estimate } from "../src/features/proposal/api";

const usd = (v: number) =>
  new Intl.NumberFormat(undefined, { style: "currency", currency: "USD" }).format(v);

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  act(() => setDisplayCurrency("USD"));
  localStorage.clear();
});

describe("formatMoney", () => {
  it.each([
    ["1", "₹95.00"],
    ["1234.50", "₹1,17,277.50"],
    ["100000", "₹95,00,000.00"],
    ["0.01", "₹0.95"],
    ["0.00", "₹0.00"],
    ["-12.34", "-₹1,172.30"],
    [" 2.5 ", "₹237.50"],
    // exact where floating point is not: 1.0150 * 95 = 96.425, rounded half up
    ["1.0150", "₹96.43"],
    ["123456789012345.67", "₹11,72,83,94,95,61,72,838.65"],
  ])("converts USD %s to %s", (value, expected) => {
    expect(formatMoney(value, "USD", "INR")).toBe(expected);
  });

  it("leaves USD display unconverted and exact", () => {
    expect(formatMoney("1234.50", "USD")).toBe(usd(1234.5));
    expect(formatMoney("-5", "USD", "USD")).toBe(usd(-5));
  });

  it("shows other currencies unchanged in their own currency", () => {
    const eur = new Intl.NumberFormat(undefined, { style: "currency", currency: "EUR" });
    expect(formatMoney("10.00", "EUR", "INR")).toBe(eur.format(10));
    expect(formatMoney("100000", "INR", "INR")).toBe("₹1,00,000.00");
  });

  it.each([null, undefined, "", "abc", "1e5"])("shows a dash for %j", (value) => {
    expect(formatMoney(value, "USD", "INR")).toBe("—");
  });
});

const estimate = {
  status: "priced",
  currency: "USD",
  estimator_version: "v1",
  scenarios: [{ name: "base", effort_hours: "10", duration_weeks: 2, total: "1000.00" }],
} as unknown as Estimate;

describe("currency preference", () => {
  it("updates rendered amounts at once and is remembered", async () => {
    render(
      <>
        <CurrencySelect />
        <EstimateSummary estimate={estimate} />
        <ConvertedHint value="2" currency="USD" />
      </>,
    );
    expect(screen.getByRole("cell", { name: usd(1000) })).toBeInTheDocument();
    expect(screen.queryByText(/converted for display/)).not.toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("Currency"), "INR");
    expect(screen.getByRole("cell", { name: "₹95,000.00" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Total (INR)" })).toBeInTheDocument();
    expect(screen.getByText(/converted for display at ₹95 = \$1/)).toBeInTheDocument();
    expect(screen.getByText("≈ ₹190.00")).toBeInTheDocument();
    expect(localStorage.getItem("display-currency")).toBe("INR");
  });

  it("still switches when storage is unavailable", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    render(
      <>
        <CurrencySelect />
        <EstimateSummary estimate={estimate} />
      </>,
    );
    await userEvent.selectOptions(screen.getByLabelText("Currency"), "INR");
    expect(screen.getByRole("cell", { name: "₹95,000.00" })).toBeInTheDocument();
  });

  it("keeps a pending estimate free of amounts", () => {
    act(() => setDisplayCurrency("INR"));
    render(<EstimateSummary estimate={{ ...estimate, status: "commercial_estimate_pending" }} />);
    expect(screen.getByRole("cell", { name: "Pending" })).toBeInTheDocument();
    expect(screen.queryByText(/₹/)).not.toBeInTheDocument();
  });
});
