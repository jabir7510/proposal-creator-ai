import { describe, expect, it } from "vitest";

import { dirtyFields, formatMoney, ifMatch } from "../src/features/estimate/api";

describe("estimate helpers", () => {
  it("formats money in the card currency and shows a dash when pending", () => {
    const usd = new Intl.NumberFormat(undefined, { style: "currency", currency: "USD" });
    expect(formatMoney("1234.50", "USD")).toBe(usd.format(1234.5));
    expect(formatMoney(null, "USD")).toBe("—");
    expect(formatMoney("10", "EUR")).toContain("10");
  });

  it("sends only fields that differ from the saved row", () => {
    const saved = { name: "A", effort_likely_hours: "40.00", depends_on: ["X"] };
    expect(dirtyFields(saved, { name: "A", effort_likely_hours: "40", depends_on: ["X"] })).toEqual(
      {},
    );
    expect(dirtyFields(saved, { name: "B", effort_likely_hours: "41" })).toEqual({
      name: "B",
      effort_likely_hours: "41",
    });
    expect(dirtyFields(saved, { depends_on: ["X", "Y"] })).toEqual({ depends_on: ["X", "Y"] });
    expect(dirtyFields(saved, { effort_likely_hours: "" })).toEqual({ effort_likely_hours: "" });
  });

  it("builds a weak If-Match from the entity version", () => {
    expect(ifMatch(3)).toEqual({ "If-Match": 'W/"3"' });
  });
});
