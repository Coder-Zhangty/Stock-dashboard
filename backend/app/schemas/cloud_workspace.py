from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.api.deps import Tier
from app.schemas.market_series import Adjustment, Market, Timeframe

Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,90}$")]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
LimitGrid = Literal["1x1", "2x1", "2x2", "3x2", "4x2"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Quota(Contract):
    panes: int
    active_alerts: int
    deep_agent_daily: int
    concurrent_scans: int


class IndicatorInstance(Contract):
    instance_id: Slug
    indicator_id: Slug
    params: dict[Slug, FiniteFloat | bool | Annotated[str, Field(max_length=80)]] = Field(default_factory=dict, max_length=32)
    colors: dict[Slug, Color] = Field(default_factory=dict, max_length=32)
    enabled: bool = True


class WorkspacePane(Contract):
    pane_index: int = Field(ge=0, lt=8)
    symbol: str | None = Field(default=None, min_length=1, max_length=160)
    market: Market | Literal["FUTU"]
    timeframe: Timeframe
    adjustment: Adjustment | None = None
    active_indicators: list[IndicatorInstance] = Field(default_factory=list, max_length=60)
    main_pane_ratio: FiniteFloat = Field(default=.72, ge=.45, le=.90)

    @model_validator(mode="after")
    def unique_instances(self):
        if len({item.instance_id for item in self.active_indicators}) != len(self.active_indicators):
            raise ValueError("Indicator instances must have unique IDs")
        return self


GRID_SIZE = {"1x1": 1, "2x1": 2, "2x2": 4, "3x2": 6, "4x2": 8}


class WorkspaceLayout(Contract):
    layout_grid: LimitGrid
    panes: list[WorkspacePane] = Field(min_length=1, max_length=8)
    crosshair: bool = True
    shared_time_axis: bool = False
    symbol_link: bool = False
    red_up: bool = False
    show_volume: bool = True
    chart_style: Literal["candles", "line"] = "candles"

    @model_validator(mode="after")
    def verify_panes(self):
        if len(self.panes) != GRID_SIZE[self.layout_grid] or sorted(p.pane_index for p in self.panes) != list(range(len(self.panes))):
            raise ValueError("Pane indices must match the layout")
        if not any(p.pane_index == 0 and p.symbol for p in self.panes):
            raise ValueError("The main pane requires a symbol")
        return self


class LayoutSummary(Contract):
    workspace_id: Slug
    workspace_name: str
    version: int
    updated_at: int


class UserWorkspaceSnapshot(LayoutSummary, WorkspaceLayout):
    user_id: str
    tier: Tier


class LayoutWrite(WorkspaceLayout):
    workspace_name: str = Field(min_length=1, max_length=72)
    version: int = Field(ge=0)


class WatchSymbol(Contract):
    code: str = Field(min_length=1, max_length=140)
    name: str = Field(min_length=1, max_length=100)
    market: Literal["SH", "SZ", "BJ", "CN", "HK", "US", "CRYPTO", "FUTU"]
    notes: str = Field(default="", max_length=500)
    added_at: str = Field(default="", max_length=48)
    instrument_type: str | None = Field(default=None, max_length=32)
    icon_url: str | None = Field(default=None, max_length=270)
    underlying_code: str | None = Field(default=None, max_length=140)


class WatchGroup(Contract):
    id: Slug
    name: str = Field(min_length=1, max_length=60)
    color: Color = "#5b93ef"
    items: list[WatchSymbol] = Field(default_factory=list, max_length=260)

    @model_validator(mode="after")
    def unique_symbols(self):
        if len({(item.market, item.code) for item in self.items}) != len(self.items):
            raise ValueError("Duplicate symbol in watch group")
        return self


class TradePreferences(Contract):
    broker: Literal["PAPER", "IBKR", "FUTU", "CCXT", "TIGER", "QMT", "PTRADE"] = "PAPER"
    risk_percent: FiniteFloat = Field(default=1, ge=.01, le=5)


class WorkspaceAssets(Contract):
    watch_groups: list[WatchGroup] = Field(default_factory=lambda: [WatchGroup(id="default", name="默认自选")], min_length=1, max_length=20)
    favorite_indicators: list[Slug] = Field(default_factory=list, max_length=500)
    trading: TradePreferences = Field(default_factory=TradePreferences)

    @model_validator(mode="after")
    def unique_groups(self):
        if len({group.id for group in self.watch_groups}) != len(self.watch_groups):
            raise ValueError("Duplicate watch group")
        if sum(len(group.items) for group in self.watch_groups) > 600:
            raise ValueError("Too many watchlist entries")
        return self


class VersionedAssets(WorkspaceAssets):
    version: int = Field(ge=0)


class HistoryEntry(Contract):
    version: int
    updated_at: int
    name: str


class RestoreRevision(Contract):
    version: int = Field(ge=0)
    target_version: int = Field(gt=0)


ChangeKind = Literal["layout", "assets", "drawings", "scripts", "alerts", "tier", "ai_profiles"]


class WorkspaceDelta(Contract):
    cursor: int
    kind: ChangeKind
    resource: str


class WorkspaceState(Contract):
    sync_region: str | None = None
    cursor: int
    tier: Tier
    quota: Quota
    layouts: list[LayoutSummary]
    assets: VersionedAssets
    delta_sync: bool = False


class ObjectVersion(HistoryEntry):
    kind: Literal["drawings", "scripts"]
    resource: str
    deleted: bool


class TierUpdate(Contract):
    tier: Tier
