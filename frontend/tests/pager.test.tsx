import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { usePager } from "../src/components/Pager";

function list(pages: number[][], hasNextPage: boolean) {
  return {
    data: { pages: pages.map((items) => ({ items })) },
    hasNextPage,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(() => Promise.resolve()),
  };
}

describe("usePager", () => {
  it("shows one page, fetches only unloaded pages and resets when filters change", async () => {
    let source = list([[1, 2]], true);
    const { result, rerender } = renderHook(({ key }) => usePager(source, key), {
      initialProps: { key: "a" },
    });
    expect(result.current).toMatchObject({ items: [1, 2], page: 1, first: 1, last: 2 });
    expect(result.current.hasPrev).toBe(false);

    await act(async () => result.current.next());
    expect(source.fetchNextPage).toHaveBeenCalledTimes(1);
    source = list([[1, 2], [3]], false);
    rerender({ key: "a" });
    expect(result.current).toMatchObject({ items: [3], page: 2, first: 3, last: 3 });
    expect(result.current.hasNext).toBe(false);

    act(() => result.current.prev());
    expect(result.current.items).toEqual([1, 2]);
    act(() => result.current.next());
    expect(source.fetchNextPage).not.toHaveBeenCalled(); // page 2 was already loaded
    expect(result.current.page).toBe(2);

    rerender({ key: "b" });
    expect(result.current.page).toBe(1);
  });
});
