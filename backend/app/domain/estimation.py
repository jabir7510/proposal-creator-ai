"""Deterministic estimator (spec section 7 stage 6 and section 8). Pure: no I/O, Decimal only.

Rules:
- Base effort per task is PERT, (low + 4 x likely + high) / 6; low and high use the task bounds.
- Task hours are quantized to cents of an hour, money is rounded ROUND_HALF_UP only at line
  totals (role-line cost, contingency, discount line), so every sum is exact and independent of
  task order.
- Scenarios vary effort and contingency, never rates.
- Without an approved rate card (or with a rate missing for a role used by the WBS) the status is
  COMMERCIAL_ESTIMATE_PENDING and every money field is None. Rates are never invented.
- Calendar duration comes from dependency- and capacity-constrained scheduling over working days
  (Monday to Friday, 8 hours per day, configurable holidays), never from dividing person-days by
  headcount.
"""

import hashlib
import heapq
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from app.domain.contracts import (
    EstimateResult,
    EstimateStatus,
    PhasePlan,
    RoleLine,
    Scenario,
    Seniority,
    WbsTask,
)

ESTIMATOR_VERSION = "est-1.0.0"
HOURS_PER_DAY = Decimal(8)
CENT = Decimal("0.01")
ZERO = Decimal(0)
MAX_TASK_HOURS = Decimal(5000)
MIN_HEADCOUNT = Decimal("0.25")
MAX_HEADCOUNT = Decimal(20)
MAX_SCHEDULE_DAYS = 20_000  # about 77 working years: a guard against runaway input
SENIORITY_ORDER = {s: i for i, s in enumerate(Seniority)}
ScenarioName = Literal["low", "base", "high"]
SCENARIOS: tuple[ScenarioName, ...] = ("low", "base", "high")


class EstimationInputError(ValueError):
    """Invalid estimator input. `code` is stable and safe to return to clients."""

    def __init__(self, code: str, message: str, details: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []


@dataclass(frozen=True)
class RoleInfo:
    key: str
    name: str
    order: int = 0
    default_allocation: Decimal = Decimal(1)


@dataclass(frozen=True)
class PhaseInfo:
    key: str
    name: str
    order: int


@dataclass(frozen=True)
class RateCardInput:
    id: uuid.UUID
    version_label: str
    currency: str
    rates: Mapping[tuple[str, Seniority], Decimal]


@dataclass(frozen=True)
class ThirdPartyCost:
    description: str
    amount: Decimal
    currency: str
    recurring: bool = False


@dataclass(frozen=True)
class Discount:
    description: str
    kind: Literal["percent", "amount"]
    value: Decimal


@dataclass(frozen=True)
class EstimateInput:
    tasks: tuple[WbsTask, ...]
    roles: Mapping[str, RoleInfo]
    phases: Mapping[str, PhaseInfo]
    rate_card: RateCardInput | None
    currency: str  # estimate currency when pending; must equal the rate card currency otherwise
    contingency: tuple[Decimal, Decimal, Decimal]  # low, base, high
    start_date: date
    holidays: frozenset[date] = frozenset()
    third_party: tuple[ThirdPartyCost, ...] = ()
    discounts: tuple[Discount, ...] = ()
    allocation: Mapping[str, Decimal] = field(default_factory=dict)  # pool_key -> headcount
    assumptions: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()
    max_tasks: int = 300
    max_discount_pct: Decimal = Decimal("1.00")


def pool_key(role_key: str, seniority: Seniority) -> str:
    """Capacity pool: one per role and seniority, e.g. `backend_engineer:senior`."""
    return f"{role_key}:{seniority.value}"


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_holidays(raw: str) -> frozenset[date]:
    """Parses the comma-separated ISO dates of the ESTIMATION_HOLIDAYS setting."""
    result: set[date] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.add(date.fromisoformat(part))
        except ValueError as exc:
            raise EstimationInputError("invalid_holiday", f"Invalid holiday date: {part}") from exc
    return frozenset(result)


# --------------------------------------------------------------------------- validation


def validate_wbs(
    tasks: Iterable[WbsTask],
    roles: Mapping[str, RoleInfo],
    phases: Mapping[str, PhaseInfo],
    *,
    max_tasks: int = 300,
) -> None:
    """Unique codes, known roles and phases, low <= likely <= high, dependencies exist, acyclic."""
    task_list = list(tasks)
    if len(task_list) > max_tasks:
        raise EstimationInputError("too_many_tasks", f"A WBS can have at most {max_tasks} tasks")
    codes: set[str] = set()
    for task in task_list:
        if not task.code.strip():
            raise EstimationInputError("invalid_task_code", "Task code cannot be empty")
        if task.code in codes:
            raise EstimationInputError(
                "duplicate_task_code",
                f"Task code {task.code} is used more than once",
                [{"field": "code", "message": task.code}],
            )
        codes.add(task.code)
    for task in task_list:
        where = [{"field": "code", "message": task.code}]
        if task.role_key not in roles:
            raise EstimationInputError(
                "unknown_role", f"Task {task.code} uses unknown role {task.role_key}", where
            )
        if task.phase not in phases:
            raise EstimationInputError(
                "unknown_phase", f"Task {task.code} uses unknown phase {task.phase}", where
            )
        if not task.effort_low_hours <= task.effort_likely_hours <= task.effort_high_hours:
            raise EstimationInputError(
                "invalid_effort_bounds", f"Task {task.code} needs low <= likely <= high", where
            )
        if task.effort_high_hours > MAX_TASK_HOURS:
            raise EstimationInputError(
                "effort_too_large", f"Task {task.code} exceeds {MAX_TASK_HOURS} hours", where
            )
        for dep in task.depends_on:
            if dep == task.code:
                raise EstimationInputError(
                    "dependency_cycle", f"Task {task.code} depends on itself", where
                )
            if dep not in codes:
                raise EstimationInputError(
                    "unknown_dependency", f"Task {task.code} depends on unknown task {dep}", where
                )
    cycle = _find_cycle({t.code: tuple(sorted(set(t.depends_on))) for t in task_list})
    if cycle:
        raise EstimationInputError(
            "dependency_cycle",
            "Task dependencies form a cycle: " + " -> ".join(cycle),
            [{"field": "depends_on", "message": code} for code in cycle],
        )


def _find_cycle(graph: Mapping[str, tuple[str, ...]]) -> list[str] | None:
    """Iterative DFS; returns one cycle as a closed path, or None."""
    white, grey, black = 0, 1, 2
    color = dict.fromkeys(graph, white)
    for root in sorted(graph):
        if color[root] != white:
            continue
        stack: list[tuple[str, int]] = [(root, 0)]
        path: list[str] = [root]
        color[root] = grey
        while stack:
            node, index = stack[-1]
            deps = graph[node]
            if index < len(deps):
                stack[-1] = (node, index + 1)
                nxt = deps[index]
                if color[nxt] == grey:
                    return [*path[path.index(nxt) :], nxt]
                if color[nxt] == white:
                    color[nxt] = grey
                    stack.append((nxt, 0))
                    path.append(nxt)
            else:
                color[node] = black
                stack.pop()
                path.pop()
    return None


# --------------------------------------------------------------------------- effort


def pert_hours(task: WbsTask) -> Decimal:
    raw = (task.effort_low_hours + 4 * task.effort_likely_hours + task.effort_high_hours) / 6
    return money(raw)


def scenario_hours(task: WbsTask, scenario: ScenarioName) -> Decimal:
    if scenario == "low":
        return money(task.effort_low_hours)
    if scenario == "high":
        return money(task.effort_high_hours)
    return pert_hours(task)


# --------------------------------------------------------------------------- calendar


class WorkCalendar:
    """Maps working-day indexes (0-based) to dates and project weeks."""

    def __init__(self, start: date, holidays: frozenset[date]) -> None:
        self.holidays = holidays
        self.week0 = start - timedelta(days=start.weekday())  # Monday of the start week
        self._days: list[date] = []
        self._cursor = start

    def _is_working(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def date_of(self, index: int) -> date:
        while len(self._days) <= index:
            while not self._is_working(self._cursor):
                self._cursor += timedelta(days=1)
            self._days.append(self._cursor)
            self._cursor += timedelta(days=1)
        return self._days[index]

    def week_of(self, index: int) -> int:
        return (self.date_of(index) - self.week0).days // 7


@dataclass(frozen=True)
class TaskSlot:
    start: int  # first working-day index with work (or the earliest start for zero effort)
    end: int  # exclusive: dependents may start on this day


def schedule(
    tasks: Iterable[WbsTask],
    hours: Mapping[str, Decimal],
    capacity: Mapping[str, Decimal],
    phase_order: Mapping[str, int],
) -> dict[str, TaskSlot]:
    """Serial schedule generation with fluid daily capacity per (role, seniority) pool.

    A task starts after all its dependencies end. Each day it uses up to min(8 h, pool capacity)
    of the pool's remaining hours, so two tasks on a pool of one person run in sequence and a
    single task never finishes faster than one person working full days. Ready tasks are taken by
    (earliest start, phase order, code), which makes the result independent of input order.
    """
    by_code = {t.code: t for t in tasks}
    dependents: dict[str, list[str]] = {code: [] for code in by_code}
    waiting: dict[str, int] = {}
    for code, task in by_code.items():
        deps = set(task.depends_on)
        waiting[code] = len(deps)
        for dep in deps:
            dependents[dep].append(code)
    used: dict[str, list[Decimal]] = {}
    slots: dict[str, TaskSlot] = {}
    ready: list[tuple[int, int, str]] = [
        (0, phase_order.get(t.phase, 0), code) for code, t in by_code.items() if not waiting[code]
    ]
    heapq.heapify(ready)
    while ready:
        earliest, _, code = heapq.heappop(ready)
        task = by_code[code]
        pool = pool_key(task.role_key, task.seniority)
        day_cap = capacity[pool] * HOURS_PER_DAY
        per_task = min(HOURS_PER_DAY, day_cap)
        days = used.setdefault(pool, [])
        left = hours[code]
        start: int | None = None
        day = earliest
        while left > 0:
            if day >= MAX_SCHEDULE_DAYS:
                raise EstimationInputError("schedule_too_long", "The schedule is too long")
            if len(days) <= day:
                days.extend([ZERO] * (day + 1 - len(days)))
            take = min(day_cap - days[day], per_task, left)
            if take > 0:
                if start is None:
                    start = day
                days[day] += take
                left -= take
            day += 1
        slots[code] = TaskSlot(start=earliest if start is None else start, end=day)
        for nxt in dependents[code]:
            waiting[nxt] -= 1
            if not waiting[nxt]:
                begin = max(slots[d].end for d in by_code[nxt].depends_on)
                heapq.heappush(ready, (begin, phase_order.get(by_code[nxt].phase, 0), nxt))
    return slots


def _duration_weeks(slots: Mapping[str, TaskSlot], calendar: WorkCalendar) -> int:
    last = max((s.end - 1 for s in slots.values() if s.end > s.start), default=None)
    return 0 if last is None else calendar.week_of(last) + 1


# --------------------------------------------------------------------------- canonical hash


def _canon(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


def input_hash(data: EstimateInput) -> str:
    """SHA-256 of every input that affects the output, in a canonical, order-free form."""
    used_roles = sorted({t.role_key for t in data.tasks})
    used_phases = sorted({t.phase for t in data.tasks})
    payload: dict[str, Any] = {
        "estimator_version": ESTIMATOR_VERSION,
        "currency": data.currency,
        "rate_card": None
        if data.rate_card is None
        else {
            "id": str(data.rate_card.id),
            "version": data.rate_card.version_label,
            "currency": data.rate_card.currency,
            "rates": sorted([r, s.value, _canon(v)] for (r, s), v in data.rate_card.rates.items()),
        },
        "contingency": [_canon(c) for c in data.contingency],
        "start_date": data.start_date.isoformat(),
        "holidays": sorted(d.isoformat() for d in data.holidays),
        "tasks": sorted(
            (
                {
                    **t.model_dump(mode="json"),
                    "effort_low_hours": _canon(t.effort_low_hours),
                    "effort_likely_hours": _canon(t.effort_likely_hours),
                    "effort_high_hours": _canon(t.effort_high_hours),
                    "depends_on": sorted(set(t.depends_on)),
                    "requirement_codes": sorted(set(t.requirement_codes)),
                }
                for t in data.tasks
            ),
            key=lambda t: str(t["code"]),
        ),
        "roles": [
            [k, data.roles[k].name, data.roles[k].order, _canon(data.roles[k].default_allocation)]
            for k in used_roles
            if k in data.roles
        ],
        "phases": [
            [k, data.phases[k].name, data.phases[k].order] for k in used_phases if k in data.phases
        ],
        "third_party": sorted(
            [c.description, _canon(c.amount), c.currency, c.recurring] for c in data.third_party
        ),
        "discounts": sorted([d.description, d.kind, _canon(d.value)] for d in data.discounts),
        "allocation": sorted([k, _canon(v)] for k, v in data.allocation.items()),
        "assumptions": list(data.assumptions),
        "exclusions": list(data.exclusions),
        "max_discount_pct": _canon(data.max_discount_pct),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


# --------------------------------------------------------------------------- calculation


def _check_commercial_inputs(data: EstimateInput) -> None:
    for name, value in data.allocation.items():
        if not MIN_HEADCOUNT <= value <= MAX_HEADCOUNT:
            raise EstimationInputError(
                "invalid_allocation",
                f"Headcount for {name} must be between {MIN_HEADCOUNT} and {MAX_HEADCOUNT}",
            )
    for cost in data.third_party:
        if cost.amount < 0:
            raise EstimationInputError("invalid_amount", "Third-party costs cannot be negative")
    percent = sum((d.value for d in data.discounts if d.kind == "percent"), ZERO)
    if any(d.value < 0 for d in data.discounts) or percent > data.max_discount_pct:
        raise EstimationInputError(
            "discount_too_large",
            f"Discounts must be between 0 and {data.max_discount_pct * 100}% in total",
        )


def calculate(data: EstimateInput) -> EstimateResult:
    """Validates the inputs and returns the full, reproducible estimate."""
    validate_wbs(data.tasks, data.roles, data.phases, max_tasks=data.max_tasks)
    _check_commercial_inputs(data)
    tasks = tuple(sorted(data.tasks, key=lambda t: t.code))
    pools = sorted(
        {(t.role_key, t.seniority) for t in tasks},
        key=lambda p: (data.roles[p[0]].order, p[0], SENIORITY_ORDER[p[1]]),
    )
    headcount = {
        pool_key(r, s): data.allocation.get(pool_key(r, s), data.roles[r].default_allocation)
        for r, s in pools
    }
    for key, value in headcount.items():
        if not MIN_HEADCOUNT <= value <= MAX_HEADCOUNT:
            raise EstimationInputError("invalid_allocation", f"Invalid headcount for {key}")

    card = data.rate_card
    missing = [pool_key(r, s) for r, s in pools if card is None or (r, s) not in card.rates]
    priced = card is not None and not missing
    currency = card.currency if card is not None and priced else data.currency
    if priced:
        for cost in data.third_party:
            if cost.currency != currency:
                raise EstimationInputError(
                    "currency_mismatch",
                    f"Third-party cost '{cost.description}' is in {cost.currency}, "
                    f"the estimate is in {currency}",
                )

    phase_order = {k: p.order for k, p in data.phases.items()}
    calendar = WorkCalendar(data.start_date, data.holidays)
    one_time = sum((c.amount for c in data.third_party if not c.recurring), ZERO)
    recurring = [c for c in data.third_party if c.recurring]

    scenarios: list[Scenario] = []
    base_slots: dict[str, TaskSlot] = {}
    base_hours: dict[str, Decimal] = {}
    for name, pct in zip(SCENARIOS, data.contingency, strict=True):
        hours = {t.code: scenario_hours(t, name) for t in tasks}
        slots = schedule(tasks, hours, headcount, phase_order)
        if name == "base":
            base_slots, base_hours = slots, hours
        effort = sum(hours.values(), ZERO)
        labour = third = contingency = discount = total = None
        if priced and card is not None:
            pool_hours: dict[tuple[str, Seniority], Decimal] = {}
            for t in tasks:
                pair = (t.role_key, t.seniority)
                pool_hours[pair] = pool_hours.get(pair, ZERO) + hours[t.code]
            labour = sum((money(h * card.rates[k]) for k, h in pool_hours.items()), ZERO)
            third = money(one_time)
            base_cost = labour + third
            contingency = money(base_cost * pct)
            subtotal = base_cost + contingency
            discount = sum(
                (
                    money(subtotal * d.value) if d.kind == "percent" else money(d.value)
                    for d in data.discounts
                ),
                ZERO,
            )
            if name == "base" and discount > money(subtotal * data.max_discount_pct):
                raise EstimationInputError(
                    "discount_too_large",
                    f"Discounts exceed {data.max_discount_pct * 100}% of the base subtotal",
                )
            discount = min(discount, subtotal)
            total = subtotal - discount
        scenarios.append(
            Scenario(
                name=name,
                effort_hours=effort,
                person_days=money(effort / HOURS_PER_DAY),
                duration_weeks=_duration_weeks(slots, calendar),
                contingency_pct=pct,
                labour_cost=labour,
                third_party_cost=third,
                contingency_amount=contingency,
                discount_amount=discount,
                total=total,
            )
        )

    roles = []
    for r, s in pools:
        hours_total = sum(
            (base_hours[t.code] for t in tasks if (t.role_key, t.seniority) == (r, s)), ZERO
        )
        rate = card.rates[(r, s)] if priced and card is not None else None
        roles.append(
            RoleLine(
                role_key=r,
                role_name=data.roles[r].name,
                seniority=s,
                headcount=headcount[pool_key(r, s)],
                hours=hours_total,
                person_days=money(hours_total / HOURS_PER_DAY),
                hourly_rate=rate,
                cost=money(hours_total * rate) if rate is not None else None,
            )
        )

    phases = _phase_plan(tasks, base_slots, base_hours, data.phases, calendar)
    assumptions = _assumptions(data, priced, missing, recurring, currency)
    exclusions = (
        *data.exclusions,
        "Travel, expenses and recurring licence or support fees unless listed.",
    )
    low, base, high = scenarios
    return EstimateResult(
        estimator_version=ESTIMATOR_VERSION,
        status=EstimateStatus.PRICED if priced else EstimateStatus.COMMERCIAL_ESTIMATE_PENDING,
        currency=currency,
        rate_card_id=card.id if card else None,
        rate_card_version=card.version_label if card else None,
        input_hash=input_hash(data),
        scenarios=(low, base, high),
        roles=tuple(roles),
        phases=phases,
        assumptions=assumptions,
        exclusions=exclusions,
    )


def _phase_plan(
    tasks: tuple[WbsTask, ...],
    slots: Mapping[str, TaskSlot],
    hours: Mapping[str, Decimal],
    phases: Mapping[str, PhaseInfo],
    calendar: WorkCalendar,
) -> tuple[PhasePlan, ...]:
    phase_of = {t.code: t.phase for t in tasks}
    plans = []
    for key in sorted({t.phase for t in tasks}, key=lambda k: (phases[k].order, k)):
        members = [t for t in tasks if t.phase == key]
        start = min(slots[t.code].start for t in members)
        end = max(max(slots[t.code].end - 1, slots[t.code].start) for t in members)
        deps = {phase_of[d] for t in members for d in t.depends_on} - {key}
        plans.append(
            PhasePlan(
                key=key,
                name=phases[key].name,
                start_week=calendar.week_of(start),
                end_week=calendar.week_of(end),
                depends_on=tuple(sorted(deps, key=lambda k: (phases[k].order, k))),
                effort_hours=sum((hours[t.code] for t in members), ZERO),
                roles=tuple(sorted({t.role_key for t in members})),
            )
        )
    return tuple(plans)


def _assumptions(
    data: EstimateInput,
    priced: bool,
    missing: list[str],
    recurring: list[ThirdPartyCost],
    currency: str,
) -> tuple[str, ...]:
    notes = [
        f"Schedule starts {data.start_date.isoformat()} on a Monday-to-Friday calendar of "
        f"8 working hours per day with {len(data.holidays)} configured holidays.",
        "Base effort per task is PERT (low + 4 x likely + high) / 6; low and high scenarios use "
        "the task bounds and their own contingency. Rates never vary between scenarios.",
        "Timeline is derived from task dependencies and team capacity per role.",
    ]
    if data.rate_card is None:
        notes.append("No approved rate card: commercial estimate pending.")
    elif missing:
        notes.append(
            "Commercial estimate pending: the approved rate card has no rate for "
            + ", ".join(missing)
            + "."
        )
    if priced and recurring:
        notes.append(
            "Recurring third-party costs are excluded from the totals: "
            + "; ".join(
                f"{c.description} ({_canon(money(c.amount))} {currency})" for c in recurring
            )
            + "."
        )
    return (*notes, *data.assumptions)
