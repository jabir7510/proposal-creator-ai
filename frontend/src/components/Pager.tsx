import { useState } from "react";

interface Paged<T> {
  data?: { pages: { items: T[] }[] };
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  fetchNextPage: () => Promise<unknown>;
}

export interface PagerState<T> {
  items: T[];
  page: number;
  first: number;
  last: number;
  hasPrev: boolean;
  hasNext: boolean;
  loading: boolean;
  prev: () => void;
  next: () => void;
}

/**
 * One page at a time over a keyset-cursor list. Pages already fetched stay in the query cache,
 * so going back is instant; "Next" fetches only when the following page is not loaded yet.
 * `resetKey` (the filters) returns to page 1 when it changes.
 */
export function usePager<T>(list: Paged<T>, resetKey = ""): PagerState<T> {
  const [state, setState] = useState({ page: 0, key: resetKey });
  if (state.key !== resetKey) setState({ page: 0, key: resetKey });
  const pages = list.data?.pages ?? [];
  const page = Math.min(state.key === resetKey ? state.page : 0, Math.max(pages.length - 1, 0));
  const items = pages[page]?.items ?? [];
  const first = pages.slice(0, page).reduce((n, p) => n + p.items.length, 0) + 1;
  const go = (p: number) => setState({ page: p, key: resetKey });
  return {
    items,
    page: page + 1,
    first,
    last: first + items.length - 1,
    hasPrev: page > 0,
    hasNext: page < pages.length - 1 || list.hasNextPage,
    loading: list.isFetchingNextPage,
    prev: () => go(page - 1),
    next: () => {
      if (page < pages.length - 1) go(page + 1);
      else void list.fetchNextPage().then(() => go(page + 1));
    },
  };
}

export function Pager<T>({ pager }: { pager: PagerState<T> }) {
  if (!pager.hasPrev && !pager.hasNext) return null;
  return (
    <nav className="pager" aria-label="Pagination">
      <span className="pager-range">
        Showing {pager.first}–{pager.last}
      </span>
      <button type="button" onClick={pager.prev} disabled={!pager.hasPrev}>
        Previous
      </button>
      <span className="pager-page" aria-current="page">
        Page {pager.page}
      </span>
      <button type="button" onClick={pager.next} disabled={!pager.hasNext || pager.loading}>
        {pager.loading ? "Loading…" : "Next"}
      </button>
    </nav>
  );
}
