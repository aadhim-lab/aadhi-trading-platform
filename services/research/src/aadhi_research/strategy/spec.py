"""The typed strategy specification and its static checks.

Everything the builder, the plain-language drafter or a client sends is parsed into
``StrategySpec`` before it is stored or run. Unknown fields, floats, oversized rule trees
and references to indicators that do not exist are refused here, with the path of each
problem, so that nothing unchecked reaches the backtester or a bot.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Annotated, Any, Final, Literal

from aadhi_contracts import models
from aadhi_contracts.base import format_decimal, parse_decimal
from aadhi_sdk.canonical import sha256_hex
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationError,
    model_validator,
)

__all__ = [
    "MARKETS",
    "MAX_TUNING_COMBINATIONS",
    "RULE_KINDS",
    "SUPPORTED_KINDS",
    "Comparison",
    "Condition",
    "DcaParams",
    "Dip",
    "FirstTarget",
    "GapParams",
    "Goal",
    "GridParams",
    "IndicatorSpec",
    "Issue",
    "Operand",
    "RebalanceParams",
    "Risk",
    "RulesParams",
    "SpecError",
    "StrategySpec",
    "parse_spec",
    "spec_hash",
    "tuning_combinations",
    "with_parameters",
]

Kind = models.StrategyKind

RULE_KINDS: Final = frozenset(
    {Kind.MOMENTUM, Kind.TREND_FOLLOWING, Kind.MEAN_REVERSION, Kind.BREAKOUT, Kind.CUSTOM_RULES}
)
SUPPORTED_KINDS: Final = RULE_KINDS | {Kind.GRID, Kind.DCA, Kind.REBALANCING, Kind.ARBITRAGE}
MAX_TUNING_COMBINATIONS: Final = 60
_MAX_CONDITION_NODES: Final = 40
_MAX_CONDITION_DEPTH: Final = 5
_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_ID = re.compile(r"[a-z]{2,5}_[0-9a-hjkmnp-tv-z]{26}")
_TUNED = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _normalise(value: Decimal) -> Decimal:
    # "2", "2.0" and "2.00" are the same rule and must give the same hash.
    return value.normalize() if value else Decimal(0)


Dec = Annotated[
    Decimal,
    BeforeValidator(parse_decimal),
    AfterValidator(_normalise),
    PlainSerializer(format_decimal, return_type=str),
]
"""An exact decimal, written as a string. A JSON float is refused."""


def _positive(value: Decimal) -> Decimal:
    if value <= 0:
        raise ValueError("must be greater than zero")
    return value


def _percent(value: Decimal) -> Decimal:
    if not 0 < value <= 100:
        raise ValueError("must be above 0 and at most 100")
    return value


Positive = Annotated[Dec, AfterValidator(_positive)]
Percent = Annotated[Dec, AfterValidator(_percent)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FirstTarget(_Strict):
    """Sell a part of a position once, at a first rise, and hold the rest."""

    rise_pct: Positive
    """How far above the average cost a close must be for the part to be sold at the next price."""
    sell_pct: Percent
    """The part of what is held that is sold there. Above 0 and below 100."""

    @model_validator(mode="after")
    def _bounds(self) -> FirstTarget:
        if self.rise_pct > 1000:
            raise ValueError("rise_pct must be at most 1000")
        if self.sell_pct >= 100:
            raise ValueError("sell_pct must be below 100: to sell everything, use take_profit_pct")
        return self


class Risk(_Strict):
    """Protective exits, applied by the runtime to every position the strategy opens."""

    stop_loss_pct: Percent | None = None
    take_profit_pct: Positive | None = None
    trailing_stop_pct: Percent | None = None
    breakeven_after_pct: Positive | None = None
    """Once the close has been this far above the average cost, the stop is never below
    the average cost again. For rule strategies only, which do not add to what they hold."""

    first_target: FirstTarget | None = None
    """A part is sold once at a first rise. The rest stays under the other exits."""

    @model_validator(mode="before")
    @classmethod
    def _left_empty(cls, data: Any) -> Any:
        """A form that leaves both values of the first target empty sends an empty object.
        That is no first target. One value without the other is still an error."""
        if isinstance(data, Mapping) and data.get("first_target") == {}:
            return {k: v for k, v in data.items() if k != "first_target"}
        return data

    @model_validator(mode="after")
    def _bounds(self) -> Risk:
        if (
            self.first_target is not None
            and self.take_profit_pct is not None
            and self.first_target.rise_pct >= self.take_profit_pct
        ):
            raise ValueError("first_target.rise_pct must be below take_profit_pct, or everything is sold before the part")  # fmt: skip
        if self.breakeven_after_pct is not None:
            if self.breakeven_after_pct > 1000:
                raise ValueError("breakeven_after_pct must be at most 1000")
            if self.take_profit_pct is not None and self.breakeven_after_pct >= self.take_profit_pct:  # fmt: skip
                raise ValueError("breakeven_after_pct must be below take_profit_pct, or the position is sold before the stop moves")  # fmt: skip
        if self.stop_loss_pct is not None and self.stop_loss_pct >= 100:
            raise ValueError("stop_loss_pct must be below 100")
        if self.trailing_stop_pct is not None and self.trailing_stop_pct >= 100:
            raise ValueError("trailing_stop_pct must be below 100")
        if self.take_profit_pct is not None and self.take_profit_pct > 1000:
            raise ValueError("take_profit_pct must be at most 1000")
        return self


MARKETS: Final[dict[models.StrategyMarket, frozenset[models.AssetClass]]] = {
    models.StrategyMarket.SHARES: frozenset({models.AssetClass.EQUITY, models.AssetClass.ETF}),
    models.StrategyMarket.CRYPTO: frozenset({models.AssetClass.CRYPTO_SPOT}),
}
"""What a strategy written for a market may trade."""


class Amount(_Strict):
    amount: Positive
    currency: str = Field(pattern=r"^[A-Z0-9]{3,10}$")


class Goal(_Strict):
    """What the author set out to do, before the rules: the market, the objective, the money
    and the largest loss. It is part of the specification, so it is hashed, versioned and
    approved with the rules, and a test or a bot that goes past it is refused."""

    market: models.StrategyMarket
    objective: models.StrategyObjective
    capital: Amount
    max_loss: Amount

    @model_validator(mode="after")
    def _bounds(self) -> Goal:
        if self.max_loss.currency != self.capital.currency:
            raise ValueError("the money and the largest loss must be in one currency")
        if self.max_loss.amount > self.capital.amount:
            raise ValueError("the largest loss cannot be more than the money set aside")
        return self


IndicatorType = Literal[
    "SMA", "EMA", "RSI", "ROC", "HIGHEST", "LOWEST", "ATR", "BOLLINGER_UPPER", "BOLLINGER_LOWER"
]
PriceField = Literal["open", "high", "low", "close", "volume"]


class IndicatorSpec(_Strict):
    type: IndicatorType
    period: int = Field(ge=2, le=500)
    source: Literal["open", "high", "low", "close"] = "close"
    width: Positive = Decimal(2)
    """Band width in standard deviations. Used by the Bollinger bands only."""


class Operand(_Strict):
    """One side of a comparison: an indicator, a price field of the bar, or a fixed number."""

    indicator: str | None = None
    price: PriceField | None = None
    value: Dec | None = None
    offset: int = Field(default=0, ge=0, le=500)
    """Bars back from the bar being decided on. Never negative: the future is not readable."""

    @model_validator(mode="after")
    def _exactly_one(self) -> Operand:
        given = [x for x in (self.indicator, self.price, self.value) if x is not None]
        if len(given) != 1:
            raise ValueError("give exactly one of indicator, price or value")
        if self.value is not None and self.offset:
            raise ValueError("a fixed value has no offset")
        return self


class Comparison(_Strict):
    left: Operand
    op: Literal["GT", "GTE", "LT", "LTE", "CROSSES_ABOVE", "CROSSES_BELOW"]
    right: Operand


class All(_Strict):
    all: list[Condition] = Field(min_length=1, max_length=10)


class AnyOf(_Strict):
    any: list[Condition] = Field(min_length=1, max_length=10)


class Not(_Strict):
    not_: Condition = Field(alias="not")
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


Condition = Comparison | All | AnyOf | Not
All.model_rebuild()
AnyOf.model_rebuild()
Not.model_rebuild()


def _walk(condition: Condition, depth: int = 1) -> Iterator[tuple[Condition, int]]:
    yield condition, depth
    children: list[Condition] = []
    if isinstance(condition, All):
        children = condition.all
    elif isinstance(condition, AnyOf):
        children = condition.any
    elif isinstance(condition, Not):
        children = [condition.not_]
    for child in children:
        yield from _walk(child, depth + 1)


class Sizing(_Strict):
    """A purchase is made smaller the more the instrument moves.

    It is sized so that a usual move of one bar, the ATR indicator named here, changes the
    account by about ``move_pct`` percent. It never uses more than the instrument's equal
    share of the allocation, and while the indicator has no value nothing is bought.
    """

    indicator: str
    move_pct: Percent


class RulesParams(_Strict):
    """Enter when ``entry`` holds, leave when ``exit`` holds. Long only."""

    indicators: dict[str, IndicatorSpec] = Field(default_factory=dict, max_length=20)
    entry: Condition
    exit: Condition | None = None
    allocation_pct: Percent = Decimal(100)
    """Share of the account put to work when every instrument is held, split equally."""
    sizing: Sizing | None = None
    """Without it every purchase uses the instrument's whole share."""

    @model_validator(mode="after")
    def _references(self) -> RulesParams:
        for name in self.indicators:
            if not _NAME.fullmatch(name):
                raise ValueError(f"indicator name {name!r} must be lower case letters, digits or _")
        if self.sizing is not None:
            sized_by = self.indicators.get(self.sizing.indicator)
            if sized_by is None:
                raise ValueError(f"indicator {self.sizing.indicator!r} is not defined")
            if sized_by.type != "ATR":
                raise ValueError("sizing needs an ATR indicator")
        nodes = 0
        for condition in filter(None, (self.entry, self.exit)):
            for node, depth in _walk(condition):
                nodes += 1
                if depth > _MAX_CONDITION_DEPTH:
                    raise ValueError(f"rules are nested deeper than {_MAX_CONDITION_DEPTH} levels")
                if isinstance(node, Comparison):
                    for operand in (node.left, node.right):
                        if (
                            operand.indicator is not None
                            and operand.indicator not in self.indicators
                        ):
                            raise ValueError(f"indicator {operand.indicator!r} is not defined")
        if nodes > _MAX_CONDITION_NODES:
            raise ValueError(f"more than {_MAX_CONDITION_NODES} rule parts")
        return self


class GridParams(_Strict):
    """Buy one step lower, sell one step higher, between two fixed prices."""

    lower: Positive
    upper: Positive
    levels: int = Field(ge=2, le=200)
    order_amount: Positive
    """Money committed at each level, in the account currency."""

    @model_validator(mode="after")
    def _range(self) -> GridParams:
        if self.upper <= self.lower:
            raise ValueError("upper must be above lower")
        return self


class Dip(_Strict):
    """A regular buy is larger while the price is well below its own average."""

    average_bars: int = Field(ge=2, le=200)
    """The average the price is held against: its closes over this many bars."""
    below_pct: Percent
    """How far below that average the close must be."""
    multiple: Positive
    """The buy is this many times the usual amount. Above 1 and at most 5."""

    @model_validator(mode="after")
    def _bounds(self) -> Dip:
        if not 1 < self.multiple <= 5:
            raise ValueError("multiple must be above 1 and at most 5")
        if self.below_pct >= 100:
            raise ValueError("below_pct must be below 100")
        return self


class DcaParams(_Strict):
    """Buy a fixed amount at a fixed rhythm, whatever the price."""

    amount: Positive
    every_bars: int = Field(ge=1, le=10_000)
    max_buys: int | None = Field(default=None, ge=1, le=100_000)
    take_profit_pct: Positive | None = None
    dip: Dip | None = None
    """Without it every buy is the same amount."""

    @model_validator(mode="after")
    def _capped(self) -> DcaParams:
        # A falling price is bought at the larger amount again and again. The number of buys
        # is what bounds the money, so with a dip it has to be said.
        if self.dip is not None and self.max_buys is None:
            raise ValueError("buying more in a dip needs max_buys, which caps the money it can use")
        return self


class RebalanceParams(_Strict):
    """Hold fixed shares of the account and trade back to them when they drift."""

    weights: dict[str, Percent] = Field(min_length=1, max_length=20)
    threshold_pct: Percent = Decimal(5)
    every_bars: int | None = Field(default=None, ge=1, le=10_000)

    @model_validator(mode="after")
    def _weights(self) -> RebalanceParams:
        for instrument_id in self.weights:
            if not _ID.fullmatch(instrument_id):
                raise ValueError(f"{instrument_id!r} is not an instrument ID")
        if sum(self.weights.values()) > 100:
            raise ValueError("weights add up to more than 100")
        return self


class GapParams(_Strict):
    """Buy a thing where it is cheaper and sell it, at the same moment, where it is dearer.

    Nothing is borrowed and nothing is moved between exchanges, so a part of the money is
    first put into holdings on each of them. A sale is made from those (ADR 0094)."""

    stock_pct: Percent = Decimal(50)
    """Share of the money that is put into holdings at the start, equally over the listings."""
    trade_pct: Percent = Decimal(10)
    """The most one purchase may use, as a share of the money."""
    min_net_pct: Dec = Decimal("0.1")
    """What has to be left of a gap after every cost, in percent of the purchase."""

    @model_validator(mode="after")
    def _bounds(self) -> GapParams:
        if self.stock_pct > 90:
            raise ValueError("stock_pct must be at most 90, or no money is left to buy with")
        if self.trade_pct > 50:
            raise ValueError("trade_pct must be at most 50")
        if not 0 <= self.min_net_pct <= 10:
            raise ValueError("min_net_pct must be from 0 to 10")
        return self


_PARAMS: Final[dict[Kind, type[_Strict]]] = {
    **dict.fromkeys(RULE_KINDS, RulesParams),
    Kind.GRID: GridParams,
    Kind.DCA: DcaParams,
    Kind.REBALANCING: RebalanceParams,
    Kind.ARBITRAGE: GapParams,
}

Scalar = int | str


class ContractUse(_Strict):
    """Trade a future or an option on the instrument the rules read, instead of that itself."""

    kind: Literal["FUTURE", "CALL", "PUT"]
    min_days: int = Field(default=10, ge=2, le=60)
    """A contract is bought only when it still has this many days to its end."""
    close_days: int = Field(default=3, ge=1, le=30)
    """It is sold this many days before its end, and the next one takes its place."""

    @model_validator(mode="after")
    def _days(self) -> ContractUse:
        if self.close_days >= self.min_days:
            raise ValueError("close_days must be less than min_days, or a contract is sold as soon as it is bought")  # fmt: skip
        return self


class StrategySpec(_Strict):
    spec_version: Literal[1] = 1
    kind: Kind
    interval: models.CandleInterval = models.CandleInterval.field_1d
    """Candle size the rules are written for."""
    params: RulesParams | GridParams | DcaParams | RebalanceParams | GapParams
    risk: Risk = Risk()
    goal: Goal | None = None
    contracts: ContractUse | None = None
    """Without it the strategy trades the instrument itself."""
    tunable: dict[str, list[Scalar]] = Field(default_factory=dict, max_length=4)
    """Values a walk-forward test may choose between, by path, for example
    ``{"params.indicators.fast.period": [10, 20]}``. Chosen on training data only."""

    @model_validator(mode="before")
    @classmethod
    def _params_by_kind(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        try:
            kind = Kind(str(data.get("kind")))
        except ValueError:
            return data
        params_type = _PARAMS.get(kind)
        if params_type is None:
            raise ValueError(f"{kind.value} strategies are not available in this release")
        raw = data.get("params")
        if isinstance(raw, Mapping):
            # Validated here so that an error names the right parameter set, not a union.
            return {**data, "params": params_type.model_validate(raw)}
        return data

    @model_validator(mode="after")
    def _tunable(self) -> StrategySpec:
        if not isinstance(self.params, _PARAMS[self.kind]):
            raise ValueError(f"params do not belong to a {self.kind.value} strategy")
        if self.contracts is not None:
            if not isinstance(self.params, RulesParams):
                raise ValueError(f"a {self.kind.value} strategy cannot trade futures or options")
            if self.params.sizing is not None:
                raise ValueError("sizing by movement reads the underlying, so it does not fit futures or options")  # fmt: skip
        if self.risk.breakeven_after_pct is not None and (
            self.contracts is not None or not isinstance(self.params, RulesParams)
        ):
            # Regular buying adds to what it holds. Each buy moves the average cost, so a high
            # from before the buy would count as a rise above the new cost.
            raise ValueError("breakeven_after_pct needs a position that is bought once and then held, so it fits rule strategies only")  # fmt: skip
        if self.risk.first_target is not None and (
            self.contracts is not None or not isinstance(self.params, RulesParams)
        ):
            raise ValueError("first_target needs a position that is bought once and then held, so it fits rule strategies only")  # fmt: skip
        if isinstance(self.params, GapParams):
            exits = self.risk.model_dump(exclude={"stop_loss_pct"}, exclude_none=True)
            if exits:
                raise ValueError(f"{min(exits)} does not fit a price gap strategy: it keeps its holdings, and only stop_loss_pct ends it")  # fmt: skip
            if self.tunable:
                raise ValueError("a price gap strategy cannot be tested on candles, so nothing in it is tunable")  # fmt: skip
        count = 1
        for path, values in self.tunable.items():
            if not path.startswith(("params.", "risk.")):
                raise ValueError(f"tunable path {path!r} must start with params. or risk.")
            if not 1 <= len(values) <= 20 or len(set(map(str, values))) != len(values):
                raise ValueError(f"tunable {path!r} needs 1 to 20 different values")
            if not all(_TUNED.fullmatch(str(value)) for value in values):
                raise ValueError(f"tunable {path!r} takes plain numbers or names")
            count *= len(values)
        if count > MAX_TUNING_COMBINATIONS:
            raise ValueError(f"more than {MAX_TUNING_COMBINATIONS} parameter combinations to try")
        return self

    def to_wire(self) -> dict[str, Any]:
        """The specification with every default filled in, as stored and hashed. One without a
        goal or contracts or without sizing is written as it was before they existed, so its hash is still
        the same."""
        wire = self.model_dump(mode="json", by_alias=True)
        if self.goal is None:
            del wire["goal"]
        if self.contracts is None:
            del wire["contracts"]
        if isinstance(self.params, RulesParams) and self.params.sizing is None:
            del wire["params"]["sizing"]
        if isinstance(self.params, DcaParams) and self.params.dip is None:
            del wire["params"]["dip"]
        if self.risk.breakeven_after_pct is None:
            del wire["risk"]["breakeven_after_pct"]
        if self.risk.first_target is None:
            del wire["risk"]["first_target"]
        return wire


class Issue(BaseModel):
    path: str
    message: str
    code: str


class SpecError(Exception):
    """The specification failed its static checks."""

    def __init__(self, issues: list[Issue]) -> None:
        super().__init__("; ".join(f"{i.path}: {i.message}" for i in issues))
        self.issues = issues


def _issues(error: ValidationError) -> list[Issue]:
    found = []
    for item in error.errors():
        path = ".".join(str(part) for part in item.get("loc", ()))
        message = str(item.get("msg", "not valid")).removeprefix("Value error, ")
        found.append(Issue(path=path or "spec", message=message, code=str(item.get("type", ""))))
    return found


def _set_path(tree: dict[str, Any], path: str, value: Scalar) -> None:
    node: Any = tree
    parts = path.split(".")
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            raise KeyError(path)
        node = node[part]
    if not isinstance(node, dict) or parts[-1] not in node:
        raise KeyError(path)
    node[parts[-1]] = value


def with_parameters(spec: StrategySpec, chosen: Mapping[str, Scalar]) -> StrategySpec:
    """The same strategy with some tunable values replaced. Checked like any other spec."""
    if not chosen:
        return spec
    tree = spec.to_wire()
    for path, value in chosen.items():
        _set_path(tree, path, value)
    return StrategySpec.model_validate(tree)


def tuning_combinations(spec: StrategySpec) -> list[dict[str, Scalar]]:
    """Every combination of the tunable values, in a fixed order. ``[{}]`` when none."""
    paths = sorted(spec.tunable)
    return [
        dict(zip(paths, values, strict=True))
        for values in itertools.product(*(spec.tunable[path] for path in paths))
    ]


def _beyond_the_goal(spec: StrategySpec) -> list[Issue]:
    """Rules that by themselves need more money than the goal sets aside."""
    if spec.goal is None:
        return []
    capital, params = spec.goal.capital, spec.params
    if isinstance(params, GridParams):
        # The highest level only sells, so at most every other level holds a lot at once.
        needed, what = params.order_amount * (params.levels - 1), "Buying at every level"
    elif isinstance(params, DcaParams):
        needed, what = params.amount, "One buy"
        if params.dip is not None:
            needed, what = params.amount * params.dip.multiple, "One buy in a dip"
    else:
        return []
    if needed <= capital.amount:
        return []
    message = f"{what} takes {format_decimal(needed)} {capital.currency}, more than the {format_decimal(capital.amount)} set aside."  # fmt: skip
    return [Issue(path="goal.capital", message=message, code="more_than_capital")]


def parse_spec(raw: Any, *, kind: Kind | None = None) -> StrategySpec:
    """Parse and check a specification. Raises ``SpecError`` listing every problem."""
    if not isinstance(raw, Mapping):
        raise SpecError([Issue(path="spec", message="must be an object", code="type")])
    data = dict(raw)
    if kind is not None:
        if "kind" in data and data["kind"] != kind.value:
            raise SpecError(
                [Issue(path="kind", message=f"the strategy is {kind.value}", code="kind_mismatch")]
            )
        data["kind"] = kind.value
    try:
        params_type = _PARAMS.get(Kind(str(data.get("kind"))))
    except ValueError:
        params_type = None
    if params_type is not None and isinstance(data.get("params"), Mapping):
        try:
            params_type.model_validate(data["params"])
        except ValidationError as error:
            issues = _issues(error)
            for issue in issues:
                issue.path = "params" if issue.path == "spec" else f"params.{issue.path}"
            raise SpecError(issues) from None
    try:
        spec = StrategySpec.model_validate(data)
    except ValidationError as error:
        raise SpecError(_issues(error)) from None
    if issues := _beyond_the_goal(spec):
        raise SpecError(issues)
    # A backtest or a bot may use any of these, so each has to stay inside the goal.
    for combination in tuning_combinations(spec):
        try:
            tuned = with_parameters(spec, combination)
        except KeyError as error:
            raise SpecError(
                [Issue(path="tunable", message=f"{error.args[0]} is not in the specification",
                       code="unknown_path")]
            ) from None  # fmt: skip
        except ValidationError as error:
            issues = _issues(error)
            for issue in issues:
                issue.path = f"tunable {combination}: {issue.path}"
            raise SpecError(issues) from None
        if issues := _beyond_the_goal(tuned):
            raise SpecError(issues)
    return spec


def spec_hash(spec: StrategySpec) -> str:
    return sha256_hex(spec.to_wire())
