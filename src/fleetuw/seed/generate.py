"""Generate the synthetic world: insureds, fleets, drivers, MVRs, CSA profiles, loss runs.

Everything is derived from the scenario seed through named sub-streams (``sub_rng``), so
each persona's data is stable even when other personas change. Faker is seeded per
persona; its output is pinned by ``uv.lock``.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from typing import Any, Final

import yaml
from faker import Faker
from pydantic import BaseModel, ConfigDict, Field

from fleetuw.domain.carrier import BasicCategory, BasicScore, CarrierSafety
from fleetuw.domain.common import cents
from fleetuw.domain.driver import CdlClass, Driver, Endorsement, License, LicenseStatus
from fleetuw.domain.extract import PolicyInfo, SubmissionExtract
from fleetuw.domain.loss import LossPeriod
from fleetuw.domain.operations import Operations, RadiusBand
from fleetuw.domain.parties import Address, Insured, Producer
from fleetuw.domain.vehicle import BodyType, Vehicle
from fleetuw.domain.vin import CHECK_DIGIT_INDEX, compute_check_digit, with_check_digit
from fleetuw.domain.violations import MvrEvent, MvrEventType
from fleetuw.seed.scenarios import (
    BrokerSpec,
    CsaSpec,
    LossSpec,
    MvrBehaviour,
    PersonaSpec,
    ScenarioSet,
    sub_rng,
    sub_seed,
)

TRACTOR_TYPES: Final = frozenset({BodyType.TRACTOR})
PRIOR_CARRIERS: Final = (
    "Great Lakes Mutual Insurance Co",
    "Heartland Casualty Company",
    "Lone Star Indemnity Corp",
    "Atlantic Commercial Assurance",
    "Bluegrass Underwriters Inc",
    "Frontier Fleet Insurance Co",
)
_FEIN_PREFIXES: Final = (
    "20",
    "26",
    "27",
    "31",
    "34",
    "36",
    "45",
    "46",
    "47",
    "72",
    "74",
    "81",
    "82",
    "83",
    "84",
    "85",
    "86",
    "87",
    "88",
)
_LICENSE_FORMATS: Final = {
    "OH": "LL######", "PA": "########", "IN": "####-##-####", "IL": "L###########",
    "TN": "#########", "LA": "#########", "TX": "########", "KS": "K########",
    "FL": "L############",
}  # fmt: skip
_NAME_WORDS: Final = (
    "Freight",
    "Transport",
    "Logistics",
    "Trucking",
    "Carriers",
    "Express",
    "Hauling",
    "Lines",
)
_ENTITIES: Final = ("LLC", "Inc", "Co", "LLC", "Inc")
_BAND_COMMODITIES: Final = {
    RadiusBand.LOCAL: (
        ["building materials", "aggregates"],
        ["food and beverage"],
        ["general freight"],
        ["paper products", "general freight"],
    ),
    RadiusBand.INTERMEDIATE: (
        ["general freight"],
        ["refrigerated food"],
        ["building materials", "general freight"],
        ["paper products"],
    ),
    RadiusBand.LONG_HAUL: (
        ["general freight"],
        ["machinery", "general freight"],
        ["refrigerated food"],
        ["steel coils", "machinery"],
    ),
}
_BAND_MILES: Final = {
    RadiusBand.LOCAL: (25, 49),
    RadiusBand.INTERMEDIATE: (60, 200),
    RadiusBand.LONG_HAUL: (250, 800),
}
_NEIGHBOURS: Final = {
    "OH": ["IN", "PA", "KY", "MI"], "PA": ["OH", "NY", "NJ", "MD"], "IN": ["OH", "IL", "KY", "MI"],
    "IL": ["IN", "WI", "IA", "MO"], "TN": ["KY", "GA", "AL", "MS"], "LA": ["TX", "MS", "AR"],
    "TX": ["OK", "LA", "NM", "AR"], "KS": ["MO", "OK", "NE", "CO"],
}  # fmt: skip


# ── VIN patterns ─────────────────────────────────────────────────────────────────────────
class VinPattern(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prefix: str = Field(pattern=r"^[A-HJ-NPR-Z0-9]{8}$")
    year: str = Field(pattern=r"^[A-HJ-NPR-Y1-9]$")
    plant: str = Field(pattern=r"^[A-HJ-NPR-Z0-9]$")
    model_year: int
    make: str
    model: str
    body_type: BodyType
    gvwr_lb: int
    cost_new: int

    def vin(self, serial: int) -> str:
        return with_check_digit(f"{self.prefix}0{self.year}{self.plant}{serial:06d}")


def load_vin_patterns(path: Path) -> list[VinPattern]:
    return [VinPattern.model_validate(p) for p in yaml.safe_load(path.read_text())["patterns"]]


def corrupt_check_digit(vin: str) -> str:
    """The same VIN with a wrong (but well-formed) check digit: a DQ_INVALID_VIN case."""
    right = compute_check_digit(vin)
    wrong = str((int(right) + 3) % 10) if right.isdigit() else "7"
    return vin[:CHECK_DIGIT_INDEX] + wrong + vin[CHECK_DIGIT_INDEX + 1 :]


# ── generated records ────────────────────────────────────────────────────────────────────
class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DriverHistory(_Record):
    driver_id: str
    status: LicenseStatus = LicenseStatus.VALID
    expires_on: date
    events: list[MvrEvent] = Field(default_factory=list)


class GeneratedSubmission(_Record):
    persona: PersonaSpec
    received_at: datetime
    extract: SubmissionExtract
    context: dict[str, Any] = Field(description="Fill-only ACORD values (completion date…)")
    carrier_safety: CarrierSafety
    csa_inspections: int
    csa_measures: dict[BasicCategory, float]
    loss_periods: list[LossPeriod]
    driver_histories: list[DriverHistory]
    mvr_behaviour: MvrBehaviour
    business_start: date

    @property
    def submission_id(self) -> str:
        return self.persona.submission_id

    @property
    def is_duplicate(self) -> bool:
        return self.persona.duplicate_of is not None

    def history(self, driver_id: str) -> DriverHistory:
        return next(h for h in self.driver_histories if h.driver_id == driver_id)


@dataclass
class _Uniques:
    vins: set[str] = field(default_factory=set)
    licenses: set[tuple[str, str]] = field(default_factory=set)
    feins: set[str] = field(default_factory=set)
    dots: set[str] = field(default_factory=set)


@dataclass
class World:
    scenarios: ScenarioSet
    submissions: list[GeneratedSubmission]

    def by_id(self, submission_id: str) -> GeneratedSubmission:
        return next(s for s in self.submissions if s.submission_id == submission_id)

    def originals(self) -> list[GeneratedSubmission]:
        """One submission per insured (duplicates share their original's data)."""
        return [s for s in self.submissions if not s.is_duplicate]

    def golden(self) -> list[GeneratedSubmission]:
        return [s for s in self.originals() if s.persona.golden]


# ── generator ────────────────────────────────────────────────────────────────────────────
class Generator:
    def __init__(self, scenarios: ScenarioSet, patterns: list[VinPattern]) -> None:
        self.s = scenarios
        self.patterns = patterns
        self.u = _Uniques()

    def world(self) -> World:
        subs: list[GeneratedSubmission] = []
        for p in [*self.s.personas, *self.background_personas()]:
            if p.duplicate_of is not None:
                subs.append(
                    self.duplicate(next(x for x in subs if x.persona.id == p.duplicate_of), p)
                )
            else:
                subs.append(self.submission(p))
        return World(scenarios=self.s, submissions=subs)

    # personas ------------------------------------------------------------------------------
    def background_personas(self) -> list[PersonaSpec]:
        bg = self.s.background
        out: list[PersonaSpec] = []
        for i in range(bg.count):
            rng = sub_rng(self.s.seed, "background", i)
            fake = _faker(self.s.seed, "background-name", i)
            state = rng.choice(bg.states)
            band = RadiusBand(
                rng.choices(list(bg.radius_weights), weights=list(bg.radius_weights.values()))[0]
            )
            lo, hi = _BAND_MILES[band]
            lo_pu, hi_pu = bg.power_units
            # Triangular with the mode at the low end: most fleets are small.
            pus = max(lo_pu, min(hi_pu, round(rng.triangular(lo_pu, hi_pu, lo_pu))))
            drivers = max(pus, round(pus * rng.uniform(*bg.drivers_per_pu)))
            brokers = [b.code for b in self.s.brokers if state in b.licensed_states]
            lr = Decimal(
                str(round(rng.uniform(float(bg.loss_ratio[0]), float(bg.loss_ratio[1])), 2))
            )
            neighbours = rng.sample(
                _NEIGHBOURS[state],
                k=min(
                    len(_NEIGHBOURS[state]), rng.randint(0 if band is RadiusBand.LOCAL else 1, 3)
                ),
            )
            out.append(
                PersonaSpec(
                    id=f"background_{i + 1:02d}",
                    submission_id=f"SUB-{self.s.as_of.year}-{bg.first_submission + i:04d}",
                    broker=rng.choice(brokers),
                    legal_name=" ".join(
                        (fake.last_name(), rng.choice(_NAME_WORDS), rng.choice(_ENTITIES))
                    ),
                    state=state,
                    city=fake.city(),
                    power_units=pus,
                    drivers=drivers,
                    radius_miles=rng.randint(lo, hi),
                    commodities=list(rng.choice(_BAND_COMMODITIES[band])),
                    operating_states=[state, *neighbours],
                    received_days_ago=rng.randint(1, 20),
                    csa=CsaSpec(percentiles={c: _bg_percentile(rng, c) for c in BasicCategory}),
                    loss=LossSpec(years=rng.randint(3, 5), loss_ratio=lr),
                    violation_rate=bg.violation_rate,
                    golden=False,
                )
            )
        return out

    def duplicate(self, original: GeneratedSubmission, p: PersonaSpec) -> GeneratedSubmission:
        broker = self.s.broker(p.broker)
        received = self._received(p)
        extract = original.extract.model_copy(update={"producer": _producer(broker)})
        context = {**original.context, "completion_date": received.date().isoformat()}
        merged = original.persona.model_copy(
            update={
                "id": p.id,
                "submission_id": p.submission_id,
                "broker": p.broker,
                "inbox_variant": p.inbox_variant,
                "received_days_ago": p.received_days_ago,
                "duplicate_of": p.duplicate_of,
                "golden": False,
                "expected": p.expected,
                "vendor_outage": p.vendor_outage,
            }
        )
        return original.model_copy(
            update={
                "persona": merged,
                "received_at": received,
                "extract": extract,
                "context": context,
            }
        )

    def submission(self, p: PersonaSpec) -> GeneratedSubmission:
        if not (p.state and p.power_units and p.drivers and p.radius_miles is not None and p.loss):
            raise ValueError(f"persona {p.id} is incomplete")  # pragma: no cover - validated
        rng = sub_rng(self.s.seed, "persona", p.id)
        fake = _faker(self.s.seed, "persona", p.id)
        broker = self.s.broker(p.broker)
        received = self._received(p)
        band = RadiusBand.from_miles(p.radius_miles)
        postal = fake.zipcode_in_state(p.state)
        insured = Insured(
            legal_name=p.legal_name or "",
            fein=self._fein(rng),
            usdot_number=self._dot(rng),
            mc_number=f"MC{rng.randint(100000, 999999)}",
            naics=_naics(p, band),
            mailing_address=Address(
                line1=fake.street_address(),
                city=p.city or fake.city(),
                state=p.state,
                postal_code=postal,
            ),
        )
        operations = Operations(
            radius_band=band,
            max_radius_miles=p.radius_miles,
            commodities=p.commodities,
            hazmat_classes=p.hazmat_classes,
            interstate=len(set(p.operating_states) | {p.state}) > 1,
            operating_states=p.operating_states or [p.state],
        )
        vehicles = self._vehicles(rng, p, band, postal)
        drivers = self._drivers(rng, fake, p, vehicles)
        histories = self._histories(rng, p, drivers)
        effective = self.s.effective_date
        extract = SubmissionExtract(
            policy=PolicyInfo(
                effective_date=effective, expiration_date=effective.replace(year=effective.year + 1)
            ),
            producer=_producer(broker),
            insured=insured,
            operations=operations,
            vehicles=vehicles,
            drivers=drivers,
            declared_vehicle_count=p.defects.declared_vehicles
            if p.defects.declared_vehicles is not None
            else len(vehicles),
            declared_driver_count=len(drivers),
        )
        safety, inspections, measures = self._carrier(rng, p, insured)
        business_start = self.s.as_of - timedelta(
            days=rng.randint(4, 30) * 365 + rng.randint(0, 364)
        )
        context = {
            "completion_date": received.date().isoformat(),
            "carrier_name": self.s.carrier.name,
            "carrier_naic": self.s.carrier.naic,
            "business_start_date": business_start.isoformat(),
            "max_radius_miles": p.radius_miles,
            "operations_description": _ops_description(p, band),
        }
        return GeneratedSubmission(
            persona=p,
            received_at=received,
            extract=extract,
            context=context,
            carrier_safety=safety,
            csa_inspections=inspections,
            csa_measures=measures,
            loss_periods=self._losses(rng, p, p.loss),
            driver_histories=histories,
            mvr_behaviour=p.mvr,
            business_start=business_start,
        )

    # parts -----------------------------------------------------------------------------------
    def _received(self, p: PersonaSpec) -> datetime:
        day = self.s.as_of - timedelta(days=p.received_days_ago)
        minutes = sub_rng(self.s.seed, "received", p.id).randint(8 * 60, 17 * 60)
        return datetime.combine(day, time(minutes // 60, minutes % 60), tzinfo=UTC)

    def _fein(self, rng: Random) -> str:
        while (
            v := f"{rng.choice(_FEIN_PREFIXES)}-{rng.randint(1_000_000, 9_999_999)}"
        ) in self.u.feins:
            pass
        self.u.feins.add(v)
        return v

    def _dot(self, rng: Random) -> str:
        while (v := str(rng.randint(1_200_000, 3_999_999))) in self.u.dots:
            pass
        self.u.dots.add(v)
        return v

    def _vehicles(
        self, rng: Random, p: PersonaSpec, band: RadiusBand, postal: str
    ) -> list[Vehicle]:
        pool = _pool(self.patterns, band, p.commodities)
        vehicles: list[Vehicle] = []
        for i in range(p.power_units or 0):
            pat = rng.choice(pool)
            while (vin := pat.vin(rng.randint(100_000, 999_999))) in self.u.vins:
                pass
            self.u.vins.add(vin)
            if p.defects.bad_check_digit_vehicle == i:
                vin = corrupt_check_digit(vin)
            vehicles.append(
                Vehicle(
                    vin=vin,
                    model_year=pat.model_year,
                    make=pat.make,
                    model=pat.model,
                    body_type=pat.body_type,
                    gvwr_lb=pat.gvwr_lb,
                    cost_new=cents(Decimal(round(pat.cost_new * rng.uniform(0.95, 1.05), -2))),
                    garaging_state=p.state,
                    garaging_postal_code=postal,
                )
            )
        return vehicles

    def _drivers(
        self, rng: Random, fake: Faker, p: PersonaSpec, vehicles: list[Vehicle]
    ) -> list[Driver]:
        cdl = CdlClass.A if any(v.body_type in TRACTOR_TYPES for v in vehicles) else CdlClass.B
        hazmat = bool(p.hazmat_classes)
        as_of = self.s.as_of
        drivers: list[Driver] = []
        for i in range(p.drivers or 0):
            age = rng.randint(24, 62)
            dob = as_of - timedelta(days=age * 365 + rng.randint(30, 330))
            eligible_from = max(_add_years(dob, 21), as_of - timedelta(days=15 * 365))
            hire = eligible_from + timedelta(
                days=rng.randint(0, max(1, (as_of - eligible_from).days - 90))
            )
            years_since_hire = max(0, (as_of - hire).days // 365)
            experience = rng.randint(
                max(1, years_since_hire),
                max(1, years_since_hire, (as_of - _add_years(dob, 21)).days // 365),
            )
            endorsements: list[Endorsement] = []
            if hazmat:
                endorsements.append(
                    Endorsement.TANKER_HAZMAT if rng.random() < 0.3 else Endorsement.HAZMAT
                )
            elif rng.random() < 0.15:
                endorsements.append(Endorsement.DOUBLES_TRIPLES)
            if not hazmat and rng.random() < 0.1:
                endorsements.append(Endorsement.TANKER)
            state = (
                p.state
                if rng.random() < 0.9
                else rng.choice(_NEIGHBOURS.get(p.state or "", [p.state or "OH"]))
            )
            drivers.append(
                Driver(
                    driver_id=f"D{i + 1:02d}",
                    first_name=fake.first_name(),
                    last_name=fake.last_name(),
                    date_of_birth=dob,
                    license=License(
                        number=self._license(rng, need(state, "state")),
                        state=state,
                        cdl_class=cdl,
                        endorsements=endorsements,
                    ),
                    hire_date=hire,
                    years_commercial_experience=experience,
                )
            )
        return drivers

    def _license(self, rng: Random, state: str) -> str:
        fmt = _LICENSE_FORMATS.get(state, "L########")
        while True:
            number = "".join(
                str(rng.randint(0, 9)) if c == "#" else chr(rng.randint(65, 90)) if c == "L" else c
                for c in fmt
            ).replace("-", "")
            if (state, number) not in self.u.licenses:
                self.u.licenses.add((state, number))
                return number

    def _histories(self, rng: Random, p: PersonaSpec, drivers: list[Driver]) -> list[DriverHistory]:
        overrides = {o.index: o for o in p.driver_overrides}
        as_of = self.s.as_of
        out: list[DriverHistory] = []
        for i, d in enumerate(drivers):
            lic = licence(d)
            events: list[MvrEvent] = []
            o = overrides.get(i)
            if o is not None:
                for v in o.violations:
                    when = _months_before(as_of, v.months_ago)
                    events.append(_violation(v.acd, when, lic.state, as_of))
            elif rng.random() < p.violation_rate:
                when = as_of - timedelta(days=rng.randint(30, 1000))
                events.append(_violation("S92", when, lic.state, as_of))
                if rng.random() < 0.2:
                    when = as_of - timedelta(days=rng.randint(30, 1000))
                    events.append(_violation("B76", when, lic.state, as_of))
            out.append(
                DriverHistory(
                    driver_id=d.driver_id,
                    status=o.license_status if o and o.license_status else LicenseStatus.VALID,
                    expires_on=as_of + timedelta(days=rng.randint(200, 1400)),
                    events=sorted(events, key=lambda e: e.event_date),
                )
            )
        return out

    def _carrier(
        self, rng: Random, p: PersonaSpec, insured: Insured
    ) -> tuple[CarrierSafety, int, dict[BasicCategory, float]]:
        spec = p.csa
        basics: list[BasicScore] = []
        measures: dict[BasicCategory, float] = {}
        for cat in BasicCategory:
            if cat in spec.percentiles:
                pct = spec.percentiles[cat]
            elif cat in (
                BasicCategory.HAZMAT_COMPLIANCE,
                BasicCategory.CONTROLLED_SUBSTANCES_ALCOHOL,
            ):
                pct = None
            else:
                pct = float(rng.randint(5, 40))
            basics.append(BasicScore.with_default_threshold(cat, pct, spec.profile))
            measures[cat] = 0.0 if pct is None else round(pct / 25, 2)
        pus = p.power_units or 0
        safety = CarrierSafety(
            dot_number=insured.usdot_number or "",
            mc_number=insured.mc_number,
            legal_name=insured.legal_name,
            authority_status=spec.authority_status,
            safety_rating=spec.safety_rating,
            profile=spec.profile,
            basics=basics,
            vehicle_oos_rate=round(rng.uniform(0.08, 0.24), 3),
            driver_oos_rate=round(rng.uniform(0.02, 0.07), 3),
            crashes_24m=rng.randint(0, max(1, pus // 8)),
            power_units=pus,
            drivers=p.drivers,
            as_of=self.s.as_of,
        )
        return safety, max(3, pus * 2 + rng.randint(0, pus)), measures

    def _losses(self, rng: Random, p: PersonaSpec, spec: LossSpec) -> list[LossPeriod]:
        as_of, eff = self.s.as_of, self.s.effective_date
        carriers = rng.sample(PRIOR_CARRIERS, 2)
        switch = rng.randint(1, spec.years)
        terms: list[tuple[date, date, int, Decimal]] = []
        for k in range(spec.years):
            start = _add_years(eff, -(k + 1))
            end = _add_years(eff, -k)
            pus = max(1, round((p.power_units or 1) * (1 - 0.06 * k)))
            earned_days = min((as_of - start).days, (end - start).days)
            premium = cents(
                Decimal(pus * rng.uniform(8500, 11500) * earned_days / (end - start).days)
            )
            terms.append((start, end, pus, premium))
        total_premium = sum((t[3] for t in terms), Decimal(0))
        weights = [rng.uniform(0.6, 1.4) for _ in terms]
        target = total_premium * spec.loss_ratio
        periods: list[LossPeriod] = []
        for k, ((start, end, pus, premium), w) in enumerate(zip(terms, weights, strict=True)):
            incurred = cents(target * Decimal(w / sum(weights)))
            paid_share = Decimal(
                str(round(rng.uniform(0.35, 0.6) if k == 0 else rng.uniform(0.8, 1.0), 3))
            )
            paid = cents(incurred * paid_share)
            years = Decimal(min((as_of - start).days, (end - start).days)) / Decimal(365)
            claims = math.floor(float(pus * years) * rng.uniform(0.12, 0.3) + 0.5)
            periods.append(
                LossPeriod(
                    carrier=carriers[0] if k < switch else carriers[1],
                    policy_effective=start,
                    policy_expiration=end,
                    earned_premium=premium,
                    paid=paid,
                    outstanding=incurred - paid,
                    claim_count=max(claims, 1 if incurred > 0 else 0),
                    power_units=pus,
                    valued_as_of=as_of,
                )
            )
        return periods


# ── helpers ──────────────────────────────────────────────────────────────────────────────
def need[T](value: T | None, what: str) -> T:
    """A field the extract model leaves optional but the generator always fills."""
    if value is None:  # pragma: no cover - the generator always fills it
        raise ValueError(f"generated {what} is missing")
    return value


def licence(d: Driver) -> License:
    """A generated driver's licence (every seeded driver has one)."""
    return need(d.license, f"licence of driver {d.driver_id}")


def _faker(seed: int, *parts: object) -> Faker:
    fake = Faker("en_US")
    fake.seed_instance(sub_seed(seed, "faker", *parts))
    return fake


def _producer(b: BrokerSpec) -> Producer:
    return Producer(name=b.name, code=b.code, contact_name=b.contact, email=b.email, phone=b.phone)


def _bg_percentile(rng: Random, cat: BasicCategory) -> float | None:
    if cat in (BasicCategory.HAZMAT_COMPLIANCE, BasicCategory.CONTROLLED_SUBSTANCES_ALCOHOL):
        return None
    return None if rng.random() < 0.15 else float(rng.randint(5, 62))


def _pool(
    patterns: Iterable[VinPattern], band: RadiusBand, commodities: list[str]
) -> list[VinPattern]:
    ps = list(patterns)
    tractors = [p for p in ps if p.body_type is BodyType.TRACTOR]
    trucks = [
        p
        for p in ps
        if p.body_type in (BodyType.BOX_TRUCK, BodyType.STRAIGHT_TRUCK, BodyType.FLATBED)
    ]
    dumps = [p for p in ps if p.body_type is BodyType.DUMP]
    if any("household" in c for c in commodities):
        return [p for p in trucks if p.body_type is BodyType.BOX_TRUCK]
    if (
        any(c in ("aggregates", "building materials") for c in commodities)
        and band is RadiusBand.LOCAL
    ):
        return dumps + trucks
    if band is RadiusBand.LOCAL:
        return trucks + tractors[:3]
    if band is RadiusBand.INTERMEDIATE:
        return tractors + trucks[:2]
    return tractors


def _naics(p: PersonaSpec, band: RadiusBand) -> str:
    if any("household" in c for c in p.commodities):
        return "484210"
    if p.hazmat_classes:
        return "484230"
    return "484110" if band is RadiusBand.LOCAL else "484121"


def _ops_description(p: PersonaSpec, band: RadiusBand) -> str:
    hazmat = f"; hazmat class {', '.join(map(str, p.hazmat_classes))}" if p.hazmat_classes else ""
    return (
        f"For-hire trucking: {', '.join(p.commodities) or 'general freight'}. "
        f"{band.value.replace('_', ' ').title()} radius up to {p.radius_miles} miles, "
        f"operating in {', '.join(p.operating_states or [p.state or ''])}{hazmat}."
    )


def _violation(acd: str, when: date, state: str, as_of: date) -> MvrEvent:
    return MvrEvent(
        type=MvrEventType.VIOLATION,
        event_date=when,
        acd_code=acd,
        conviction_date=min(when + timedelta(days=35), as_of),
        state=state,
        is_commercial=True,
    )


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def _months_before(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, min(d.day, 28))


def generate_world(scenarios: ScenarioSet, patterns: list[VinPattern]) -> World:
    return Generator(scenarios, patterns).world()
