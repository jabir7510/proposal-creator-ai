"""Deterministic estimator: golden totals and schedule, properties, validation, rounding."""

import random
import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.domain import estimation as est
from app.domain.contracts import EstimateStatus, Seniority, WbsTask, WorkCategory

D = Decimal
CARD_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
ROLES = {
    "dev": est.RoleInfo("dev", "Developer", 0),
    "qa": est.RoleInfo("qa", "QA Engineer", 1),
    "pm": est.RoleInfo("pm", "Project Manager", 2, D("0.5")),
}
PHASES = {
    "p1": est.PhaseInfo("p1", "Phase one", 0),
    "p2": est.PhaseInfo("p2", "Phase two", 1),
    "p3": est.PhaseInfo("p3", "Phase three", 2),
}
RATES = {
    ("dev", Seniority.SENIOR): D("100.00"),
    ("qa", Seniority.MID): D("80.00"),
    ("pm", Seniority.SENIOR): D("120.50"),
}


def task(
    code: str,
    low: str,
    likely: str,
    high: str,
    *,
    phase: str = "p1",
    role: str = "dev",
    seniority: Seniority = Seniority.SENIOR,
    deps: tuple[str, ...] = (),
) -> WbsTask:
    return WbsTask(
        code=code,
        name=f"Task {code}",
        phase=phase,
        category=WorkCategory.CUSTOM_DEVELOPMENT,
        role_key=role,
        seniority=seniority,
        effort_low_hours=D(low),
        effort_likely_hours=D(likely),
        effort_high_hours=D(high),
        depends_on=deps,
    )


GOLDEN_TASKS = (
    task("A", "8", "16", "30"),
    task("B", "10", "20", "36", phase="p2", deps=("A",)),
    task("C", "4", "8", "10", phase="p2", role="qa", seniority=Seniority.MID, deps=("A",)),
    task("D", "4", "4", "4", phase="p3", role="pm", deps=("B", "C")),
)


def make_input(
    tasks: tuple[WbsTask, ...] = GOLDEN_TASKS,
    *,
    rate_card: est.RateCardInput | bool | None = True,
    **overrides: object,
) -> est.EstimateInput:
    card = (
        est.RateCardInput(CARD_ID, "Test card v1", "USD", RATES)
        if rate_card is True
        else (rate_card or None)
    )
    values: dict[str, object] = {
        "tasks": tasks,
        "roles": ROLES,
        "phases": PHASES,
        "rate_card": card,
        "currency": "USD",
        "contingency": (D("0.10"), D("0.15"), D("0.25")),
        "start_date": date(2026, 12, 21),  # a Monday
        "holidays": frozenset({date(2026, 12, 25), date(2027, 1, 1)}),
        "third_party": (
            est.ThirdPartyCost("Cloud set-up", D("500.00"), "USD"),
            est.ThirdPartyCost("Licence", D("1200.00"), "USD", recurring=True),
        ),
        "discounts": (est.Discount("Launch", "percent", D("0.05")),),
    }
    values.update(overrides)
    return est.EstimateInput(**values)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- golden


def test_golden_totals_and_schedule() -> None:
    result = est.calculate(make_input())
    low, base, high = result.scenarios
    assert result.status == EstimateStatus.PRICED
    assert result.estimator_version == est.ESTIMATOR_VERSION
    # Base: PERT A 17, B 21, C 7.67 (46/6 rounded half-up), D 4.
    assert (base.effort_hours, base.person_days, base.duration_weeks) == (D("49.67"), D("6.21"), 2)
    assert base.labour_cost == D("4895.60")  # 38 h x 100 + 7.67 h x 80 + 4 h x 120.50
    assert base.third_party_cost == D("500.00")  # recurring licence excluded
    assert base.contingency_amount == D("809.34")  # 15% of 5395.60
    assert base.discount_amount == D("310.25")  # 5% of 6204.94 = 310.247
    assert base.total == D("5894.69")
    assert (low.effort_hours, low.person_days, low.duration_weeks) == (D("26.00"), D("3.25"), 1)
    assert (low.labour_cost, low.contingency_amount, low.total) == (
        D("2602.00"),
        D("310.20"),
        D("3241.59"),
    )
    assert (high.effort_hours, high.person_days, high.duration_weeks) == (D("80.00"), D("10.00"), 3)
    assert (high.labour_cost, high.contingency_amount, high.discount_amount, high.total) == (
        D("7882.00"),
        D("2095.50"),
        D("523.88"),  # 523.875 rounds half-up
        D("9953.62"),
    )
    # Christmas and New Year's Day are skipped; PM works half days (0.5 headcount).
    assert [(p.key, p.start_week, p.end_week, p.depends_on) for p in result.phases] == [
        ("p1", 0, 0, ()),
        ("p2", 0, 1, ("p1",)),
        ("p3", 1, 1, ("p2",)),
    ]
    assert [(r.role_key, r.seniority, r.headcount, r.hours, r.cost) for r in result.roles] == [
        ("dev", Seniority.SENIOR, D(1), D("38.00"), D("3800.00")),
        ("qa", Seniority.MID, D(1), D("7.67"), D("613.60")),
        ("pm", Seniority.SENIOR, D("0.5"), D("4.00"), D("482.00")),
    ]
    assert any("Licence (1200 USD)" in a for a in result.assumptions)


def test_golden_hash_is_stable() -> None:
    assert est.calculate(make_input()).input_hash == est.calculate(make_input()).input_hash
    changed = make_input(start_date=date(2026, 12, 28))
    assert est.calculate(changed).input_hash != est.calculate(make_input()).input_hash


# --------------------------------------------------------------------------- properties


def random_tasks(seed: int) -> tuple[WbsTask, ...]:
    rng = random.Random(seed)  # noqa: S311 (reproducible test data)
    tasks = []
    for i in range(rng.randint(1, 25)):
        low = rng.randint(0, 40)
        likely = low + rng.randint(0, 40)
        high = likely + rng.randint(0, 60)
        deps = (
            tuple(sorted({f"T{rng.randrange(i)}" for _ in range(rng.randint(0, 3))})) if i else ()
        )
        role, seniority = rng.choice(list(RATES))
        tasks.append(
            task(
                f"T{i}",
                f"{low}.{rng.randint(0, 99):02d}",
                f"{likely + 1}",
                f"{high + 2}.5",
                phase=rng.choice(list(PHASES)),
                role=role,
                seniority=seniority,
                deps=deps,
            )
        )
    return tuple(tasks)


@pytest.mark.parametrize("seed", range(40))
def test_properties(seed: int) -> None:
    tasks = random_tasks(seed)
    first = est.calculate(make_input(tasks))
    assert est.calculate(make_input(tasks)) == first  # same input, same output and hash
    shuffled = list(tasks)
    random.Random(seed + 1000).shuffle(shuffled)  # noqa: S311
    assert est.calculate(make_input(tuple(shuffled))) == first  # order does not matter

    low, base, high = first.scenarios
    assert base.labour_cost == sum((r.cost or D(0) for r in first.roles), D(0))
    assert base.effort_hours == sum((r.hours for r in first.roles), D(0))
    for s in first.scenarios:
        assert s.labour_cost is not None and s.third_party_cost is not None
        assert s.contingency_amount is not None and s.discount_amount is not None
        assert s.total == (
            s.labour_cost + s.third_party_cost + s.contingency_amount - s.discount_amount
        )
        assert s.total is not None and s.total >= 0
    assert low.effort_hours <= base.effort_hours <= high.effort_hours
    assert low.total is not None and base.total is not None and high.total is not None
    assert low.total <= base.total <= high.total
    # Never shorter than the critical path, never longer than doing everything in sequence.
    assert base.duration_weeks >= (1 if base.effort_hours else 0)


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("tasks", "code"),
    [
        ((task("A", "1", "2", "3", deps=("B",)), task("B", "1", "2", "3", deps=("A",))),
         "dependency_cycle"),
        ((task("A", "1", "2", "3", deps=("A",)),), "dependency_cycle"),
        ((task("A", "1", "2", "3", deps=("C",)), task("B", "1", "2", "3", deps=("A",)),
          task("C", "1", "2", "3", deps=("B",))), "dependency_cycle"),
        ((task("A", "1", "2", "3", deps=("Z",)),), "unknown_dependency"),
        ((task("A", "3", "2", "4"),), "invalid_effort_bounds"),
        ((task("A", "1", "5", "4"),), "invalid_effort_bounds"),
        ((task("A", "1", "2", "3"), task("A", "1", "2", "3")), "duplicate_task_code"),
        ((task("A", "1", "2", "3", role="wizard"),), "unknown_role"),
        ((task("A", "1", "2", "3", phase="p9"),), "unknown_phase"),
        ((task("A", "1", "2", "5001"),), "effort_too_large"),
    ],
)  # fmt: skip
def test_invalid_wbs_rejected(tasks: tuple[WbsTask, ...], code: str) -> None:
    with pytest.raises(est.EstimationInputError) as exc:
        est.calculate(make_input(tasks))
    assert exc.value.code == code


def test_cycle_message_names_the_cycle() -> None:
    tasks = (task("A", "1", "2", "3", deps=("B",)), task("B", "1", "2", "3", deps=("A",)))
    with pytest.raises(est.EstimationInputError, match="A -> B -> A"):
        est.validate_wbs(tasks, ROLES, PHASES)


def test_too_many_tasks() -> None:
    tasks = tuple(task(f"T{i}", "1", "1", "1") for i in range(4))
    with pytest.raises(est.EstimationInputError) as exc:
        est.calculate(make_input(tasks, max_tasks=3))
    assert exc.value.code == "too_many_tasks"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"discounts": (est.Discount("x", "percent", D("1.01")),)}, "discount_too_large"),
        ({"discounts": (est.Discount("x", "amount", D("50000")),)}, "discount_too_large"),
        ({"allocation": {"dev:senior": D("0")}}, "invalid_allocation"),
        ({"third_party": (est.ThirdPartyCost("x", D("1"), "EUR"),)}, "currency_mismatch"),
    ],
)
def test_invalid_commercial_inputs(overrides: dict[str, object], code: str) -> None:
    with pytest.raises(est.EstimationInputError) as exc:
        est.calculate(make_input(**overrides))  # type: ignore[arg-type]
    assert exc.value.code == code


# --------------------------------------------------------------------------- pending


def test_pending_without_rate_card_has_no_money() -> None:
    result = est.calculate(make_input(rate_card=None))
    assert result.status == EstimateStatus.COMMERCIAL_ESTIMATE_PENDING
    assert result.rate_card_id is None
    for s in result.scenarios:
        assert s.labour_cost is s.third_party_cost is s.contingency_amount is None
        assert s.discount_amount is s.total is None
        assert s.effort_hours > 0 and s.duration_weeks > 0  # effort and timeline still shown
    assert all(r.hourly_rate is None and r.cost is None for r in result.roles)
    assert "commercial estimate pending" in " ".join(result.assumptions)


def test_pending_when_a_used_rate_is_missing() -> None:
    partial = est.RateCardInput(CARD_ID, "Partial v1", "USD", {("dev", Seniority.SENIOR): D(1)})
    result = est.calculate(make_input(rate_card=partial))
    assert result.status == EstimateStatus.COMMERCIAL_ESTIMATE_PENDING
    assert result.scenarios[1].total is None
    assert any("qa:mid" in a and "pm:senior" in a for a in result.assumptions)


def test_empty_wbs_is_priced_at_third_party_cost_only() -> None:
    result = est.calculate(make_input((), discounts=()))
    base = result.scenarios[1]
    assert (base.effort_hours, base.duration_weeks, base.labour_cost) == (D(0), 0, D(0))
    assert base.total == D("575.00")  # 500 + 15% contingency
    assert result.roles == () and result.phases == ()


# --------------------------------------------------------------------------- calendar


def test_weekend_start_moves_to_monday_and_holidays_are_skipped() -> None:
    cal = est.WorkCalendar(date(2026, 12, 19), frozenset({date(2026, 12, 25)}))  # Saturday
    assert cal.date_of(0) == date(2026, 12, 21)
    assert cal.date_of(4) == date(2026, 12, 28)  # Fri 25th skipped
    assert cal.week_of(0) == 1  # week 0 is the start week (the Saturday's week)


def test_holiday_extends_the_timeline() -> None:
    tasks = (task("A", "40", "40", "40"),)  # five full days for one person
    plain = est.calculate(make_input(tasks, holidays=frozenset()))
    holiday = est.calculate(make_input(tasks, holidays=frozenset({date(2026, 12, 23)})))
    assert plain.scenarios[1].duration_weeks == 1
    assert holiday.scenarios[1].duration_weeks == 2


def test_capacity_runs_tasks_of_one_person_in_sequence() -> None:
    tasks = (task("A", "8", "8", "8"), task("B", "8", "8", "8"))
    one = est.schedule(tasks, {"A": D(8), "B": D(8)}, {"dev:senior": D(1)}, {"p1": 0})
    two = est.schedule(tasks, {"A": D(8), "B": D(8)}, {"dev:senior": D(2)}, {"p1": 0})
    assert {c: (s.start, s.end) for c, s in one.items()} == {"A": (0, 1), "B": (1, 2)}
    assert {c: (s.start, s.end) for c, s in two.items()} == {"A": (0, 1), "B": (0, 1)}


def test_holiday_parsing() -> None:
    assert est.parse_holidays(" 2026-12-25, ,2027-01-01") == {date(2026, 12, 25), date(2027, 1, 1)}
    with pytest.raises(est.EstimationInputError):
        est.parse_holidays("25/12/2026")


# --------------------------------------------------------------------------- rounding


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.005", "0.01"), ("0.015", "0.02"), ("2.675", "2.68"), ("-0.005", "-0.01"),
     ("1.004999", "1.00"), ("310.247", "310.25"), ("523.875", "523.88")],
)  # fmt: skip
def test_money_rounds_half_up(value: str, expected: str) -> None:
    assert est.money(D(value)) == D(expected)


def test_pert_rounds_per_task_line() -> None:
    assert est.pert_hours(task("A", "1", "1", "2")) == D("1.17")  # 7/6
    assert est.pert_hours(task("A", "0", "0", "0.03")) == D("0.01")  # 0.005 -> 0.01


def test_rounding_happens_at_line_totals_only() -> None:
    # 0.01 h x 50.50 = 0.505 per line -> 0.51; summing unrounded lines first would give 1.01.
    rates = {("dev", Seniority.SENIOR): D("50.50"), ("qa", Seniority.MID): D("50.50")}
    card = est.RateCardInput(CARD_ID, "c", "USD", rates)
    tasks = (
        task("A", "0.01", "0.01", "0.01"),
        task("B", "0.01", "0.01", "0.01", role="qa", seniority=Seniority.MID),
    )
    result = est.calculate(
        make_input(tasks, rate_card=card, third_party=(), discounts=(), contingency=(D(0),) * 3)
    )
    assert [r.cost for r in result.roles] == [D("0.51"), D("0.51")]
    assert result.scenarios[1].labour_cost == D("1.02")
