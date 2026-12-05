"""Natural-language indicator generation, scoped definitions, and strategy execution."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import numpy as np
from pydantic import ValidationError

from app.api.deps import SessionUser
from app.core.config import settings
from app.core.database import get_db
from app.schemas.indicator import IndicatorCalculation, IndicatorManifest, IndicatorPayload
from app.schemas.indicator_studio import BacktestRequest, ChartContext, GeneratedDraft, GeneratedIndicator, GeneratedSummary, GenerationRequest
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services.indicator_backtest import simulate
from app.services.indicator_clock import DAY_MS, MINUTES, confirmed_bars
from app.services.indicator_engine import serialize_payload, validate_params
from app.services.indicator_process import run_indicator
from app.services.indicator_sandbox import SandboxError, validate_program
from app.services.market_gateway import Instrument, load_series, parse_expression
from app.services.provider_catalog_service import ProviderCatalogService
from app.services.usage_analytics_service import UsageAnalyticsService

BAR_FIELDS = ("open", "high", "low", "close", "volume")
MAX_SAVED = 50
_generating: set[str] = set()

SYSTEM_PROMPT = """Compile the user's chart indicator or long-only strategy into a single JSON object.
Follow the requested language for name and description. Explain the actual rule, including any assumptions.
Return only JSON (no Markdown). If the rule needs any unsupported operation or is underspecified, return
{"error":"brief explanation in the user's language"} rather than approximating a different rule.
Only use the chart's current OHLCV, no other timeframes, instruments, dates or external data.
The `code` string contains `def calculate(bars, params):`, with at most 25 straight-line local assignments
and a final literal dictionary. No imports. The listed ta and np functions are already available.
Read bars["open"], ["high"], ["low"], ["close"], ["volume"], ["hl2"], ["hlc3"]; read params by literal input ID.
For a configurable source, params["source"] itself resolves to the selected vector; do not index bars with it.
Expressions permit finite numeric and boolean constants, + - * /, comparisons, & | ~, and simple tuple unpacking.
No indexing vectors, loops, comprehensions, aggregate statistics over the full dataset, or forward shifts.
Operators (positional args only):
ta.sma(src, n), ta.ema(src, n), ta.wma(src, n), ta.rsi(src, n), ta.stdev(src, n),
ta.highest(src, n), ta.lowest(src, n), ta.macd(src, fast, slow, signal) -> (difference, signal, hist),
ta.stoch(high, low, close, length, d, smooth) -> (k, d), ta.atr(high, low, close, n),
ta.bollinger_bands(src, n, mult) -> (upper, basis, lower), ta.crossover(a, b), ta.crossunder(a, b),
ta.vwap(high, low, close, volume), ta.lag(src, positive_bars), ta.where(condition, yes, no),
np.abs(src), np.minimum(a, b), np.maximum(a, b).
Periods are integers 1..500. Unsupported future-dependent calculations must be rejected. Missing data propagates.
The result keys exactly equal plot IDs plus `entry` and `exit` when has_strategy is true.
Use strategy only if both entry and exit conditions are specified (or clearly delegated); both outputs are boolean.
The strategy evaluates at bar close and fills the next tradable open. Plotted signals use marker and boolean data.
Band plots return (upper, lower). Use `main` for price overlay, `sub_1` etc for independent scales.
For marker plots specify position and shape. Use 6-digit hex colors. IDs must be lowercase identifiers.
Every input has id, label, label_en, type, default. For numeric inputs also supply min, max, step, all consistent.
The select/source options are limited to OHLCV vectors. This is the response schema:
""" + json.dumps(GeneratedDraft.model_json_schema(), ensure_ascii=False)

EXAMPLE = GeneratedDraft(
    name="双均线交叉示例", name_en="Moving average crossover example",
    description="短均线上穿长均线时入场，下穿时离场。两条均线和交叉信号显示在主图上。",
    overlay=True, has_strategy=True,
    inputs=[
        {"id": "fast", "label": "短均线周期", "label_en": "Fast length", "type": "int", "default": 9, "min": 2, "max": 20, "step": 1},
        {"id": "slow", "label": "长均线周期", "label_en": "Slow length", "type": "int", "default": 21, "min": 21, "max": 100, "step": 1},
    ],
    plots=[
        {"id": "fast_ma", "title": "Fast MA", "type": "line", "pane": "main", "color": "#819CF5"},
        {"id": "slow_ma", "title": "Slow MA", "type": "line", "pane": "main", "color": "#F0AE68"},
        {"id": "buy_signal", "title": "Entry signal", "type": "marker", "pane": "main",
         "color": "#3DB69F", "shape": "arrowUp", "position": "belowBar"},
        {"id": "sell_signal", "title": "Exit signal", "type": "marker", "pane": "main",
         "color": "#DF7181", "shape": "arrowDown", "position": "aboveBar"},
    ],
    code="""def calculate(bars, params):
    close = bars["close"]
    fast = ta.sma(close, params["fast"])
    slow = ta.sma(close, params["slow"])
    buy = ta.crossover(fast, slow)
    sell = ta.crossunder(fast, slow)
    return {"fast_ma": fast, "slow_ma": slow, "buy_signal": buy, "sell_signal": sell, "entry": buy, "exit": sell}
""",
)


class ModelUnavailable(RuntimeError):
    pass


class GenerationBusy(RuntimeError):
    pass


class IndicatorNotFound(LookupError):
    pass


def list_saved(user_id: str) -> list[GeneratedSummary]:
    with get_db() as connection:
        rows = connection.execute(
            "SELECT definition_json FROM generated_indicators WHERE user_id=? ORDER BY created_at DESC, indicator_id",
            (user_id,),
        ).fetchall()
    return [GeneratedSummary.model_validate_json(row["definition_json"]) for row in rows]


def get_saved(user_id: str, indicator_id: str) -> GeneratedIndicator:
    with get_db() as connection:
        row = connection.execute(
            "SELECT definition_json FROM generated_indicators WHERE user_id=? AND indicator_id=?", (user_id, indicator_id),
        ).fetchone()
    if row is None:
        raise IndicatorNotFound("Generated indicator not found")
    return GeneratedIndicator.model_validate_json(row["definition_json"])


def remove_saved(user_id: str, indicator_id: str, *, device=None):
    from app.services.cloud_workspace import record_object

    with get_db() as connection:
        row = connection.execute(
            "DELETE FROM generated_indicators WHERE user_id=? AND indicator_id=? RETURNING definition_json", (user_id, indicator_id),
        ).fetchone()
        if not row:
            raise IndicatorNotFound("Generated indicator not found")
        record_object(connection, user_id, "scripts", indicator_id, row["definition_json"], None, device=device)


def _save(user_id: str, definition: GeneratedIndicator, *, device=None):
    with get_db() as connection:
        save_definition(connection, user_id, definition, device=device)


def save_definition(connection, user_id: str, definition: GeneratedIndicator, *, device=None):
    from app.services.cloud_workspace import record_object

    data = definition.model_dump_json()
    cursor = connection.execute(
        """INSERT INTO generated_indicators (user_id, indicator_id, definition_json, created_at)
           SELECT ?, ?, ?, ? WHERE (SELECT COUNT(*) FROM generated_indicators WHERE user_id=?) < ?""",
        (user_id, definition.manifest.indicator_id, data, datetime.now(timezone.utc).isoformat(), user_id, MAX_SAVED),
    )
    if not cursor.rowcount:
        raise ValueError(f"Delete an existing indicator before exceeding {MAX_SAVED} saved indicators")
    record_object(connection, user_id, "scripts", definition.manifest.indicator_id, None, data, device=device)


def _output_types(plots, has_strategy: bool) -> dict[str, str]:
    types = {plot.id: plot.type for plot in plots}
    if has_strategy:
        types.update(entry="marker", exit="marker")
    return types


async def evaluate_definition(definition: GeneratedIndicator, series: StandardOHLCV, params: dict) -> dict:
    if not series.bars:
        raise ValueError("No bars are available for this indicator")
    if definition.manifest.needs_volume and series.volume_unit not in {"shares", "base_asset"}:
        raise ValueError("This indicator requires a known volume unit")
    rows = {key: [getattr(bar, key) for bar in series.bars] for key in BAR_FIELDS}
    sessions = [bar.timestamp // DAY_MS for bar in series.bars] if series.timeframe in MINUTES else None
    outputs = _output_types(definition.manifest.plots, definition.has_strategy)
    return await run_indicator(definition.code, rows, params, outputs, sessions)


def _payload(definition: GeneratedIndicator, bars: list[OHLCVBar], values: dict) -> IndicatorPayload:
    numbers = {}
    for plot in definition.manifest.plots:
        data = values[plot.id]
        numbers[plot.id] = tuple(np.asarray(side, dtype=float) for side in data) if plot.type == "band" \
            else np.asarray(data, dtype=float)
    return serialize_payload(definition.manifest, [bar.timestamp for bar in bars], numbers)


async def prepare_definition(draft: GeneratedDraft, provider_model: str, history: StandardOHLCV) -> GeneratedIndicator:
    outputs = _output_types(draft.plots, draft.has_strategy)
    _, needs_volume = validate_program(draft.code, {field.id for field in draft.inputs}, set(outputs))
    needs_volume |= any("volume" in (field.options or []) for field in draft.inputs)
    manifest = IndicatorManifest(
        indicator_id=f"ai_{uuid4().hex}", name=draft.name, name_en=draft.name_en, overlay=draft.overlay,
        inputs=draft.inputs, plots=draft.plots, execution="server", needs_volume=needs_volume,
    )
    params = validate_params(manifest, {})
    definition = GeneratedIndicator(manifest=manifest, description=draft.description, has_strategy=draft.has_strategy,
                                    provider_model=provider_model, code=draft.code)
    values = await evaluate_definition(definition, history, params)
    _payload(definition, history.bars, values)
    return definition


async def _install(user: SessionUser, request: ChartContext | GenerationRequest,
                   draft: GeneratedDraft, provider_model: str) -> GeneratedIndicator:
    history = await load_series(request.symbol, request.market, request.timeframe, 390)
    definition = await prepare_definition(draft, provider_model, history)
    _save(user.id, definition, device=user.session_id)
    return definition


async def prepare_from_prompt(user: SessionUser, request: GenerationRequest, history: StandardOHLCV, prior=None):
    draft, model = await _compile(user, request, prior)
    try:
        return await prepare_definition(draft, model, history)
    except SandboxError as exc:
        draft, model = await _compile(user, request, prior, repair=(draft, str(exc)))
        return await prepare_definition(draft, model, history)


async def _compile(user: SessionUser, request: GenerationRequest, prior: GeneratedIndicator | None,
                   repair: tuple[GeneratedDraft, str] | None = None):
    from app.services.llm_profiles import runtime as profile_runtime

    catalog = ProviderCatalogService(settings)
    if not catalog.get_catalog_for_user(user).permissions.allow_agent_mode:
        raise PermissionError("AI indicator generation is disabled for this account")
    _, custom = await asyncio.to_thread(profile_runtime, user.id, "chart_agent")
    if custom:
        provider, model, runtime = custom.primary["protocol"], custom.primary["model"], custom
        registry_model = None
    else:
        provider, model = catalog.resolve_model(request.model, role=user.role, user_id=user.id)
        runtime = catalog.get_provider_runtime(provider)
        registry_model = catalog.registry.get_model(model)
    if provider == "mock" or not runtime or not runtime.api_key or not runtime.base_url:
        raise ModelUnavailable("No configured AI model is selected. Select a configured model or load the built-in example.")
    if registry_model and registry_model.type not in {"chat", "vision"}:
        raise ValueError("Select a model that supports text chat")
    task = {"instruction": request.prompt, "timeframe": request.timeframe, "market": request.market}
    if prior:
        task["previous_indicator"] = prior.model_dump()
    if repair:
        draft, issue = repair
        task["rejected_draft"] = draft.model_dump()
        task["validation_error"] = issue[:420]
        task["repair_instruction"] = "Correct the rejected draft using only the listed operators. Keep the requested logic."
    content = json.dumps(task, ensure_ascii=False)
    body = {
        "model": registry_model.internal_name if registry_model else model,
        "max_tokens": 3600,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
    }
    if provider == "deepseek" and body["model"].startswith("deepseek-v4"):
        body["thinking"] = {"type": "disabled"}
    try:
        if custom:
            reply = (await custom.completion(body)).get("content")
            if custom.effective:
                provider, model = custom.effective["protocol"], custom.effective["model"]
        else:
            async with asyncio.timeout(55), httpx.AsyncClient(timeout=httpx.Timeout(min(settings.request_timeout, 50), connect=10)) as client:
                async with client.stream("POST", f"{runtime.base_url.rstrip('/')}/chat/completions",
                                         headers={"Authorization": f"Bearer {runtime.api_key}"}, json=body) as response:
                    response.raise_for_status()
                    result = bytearray()
                    async for chunk in response.aiter_bytes():
                        result.extend(chunk)
                        if len(result) > 96_000:
                            raise ModelUnavailable("The AI provider returned an oversized response")
            reply = json.loads(result)["choices"][0]["message"]["content"]
        if not isinstance(reply, str) or len(reply) > 40_000:
            raise ValueError("Invalid message content")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ModelUnavailable("The AI provider returned no usable completion") from exc
    UsageAnalyticsService(settings).record_chat_usage(
        user=user, conversation_id=None, provider=provider, model=model, mode="Indicator",
        prompt_text=f"{SYSTEM_PROMPT}\n{content}", completion_text=reply, attachment_count=0,
        last_user_message_preview=request.prompt,
    )
    reply = reply.strip()
    if reply.startswith("```") and reply.endswith("```"):
        reply = reply.partition("\n")[2][:-3].strip()
    try:
        proposal = json.loads(reply)
        if isinstance(proposal, dict) and isinstance(proposal.get("error"), str):
            raise SandboxError(proposal["error"][:420])
        return GeneratedDraft.model_validate(proposal), model
    except (json.JSONDecodeError, RecursionError, ValidationError) as exc:
        raise SandboxError("The model output did not match the indicator schema; clarify the rule and retry.") from exc


async def generate(user: SessionUser, request: GenerationRequest) -> GeneratedIndicator:
    if user.id in _generating or len(_generating) >= 4:
        raise GenerationBusy("An indicator is already being generated; retry shortly")
    _generating.add(user.id)
    try:
        if len(list_saved(user.id)) >= MAX_SAVED:
            raise ValueError(f"Delete an existing indicator before exceeding {MAX_SAVED} saved indicators")
        prior = get_saved(user.id, request.parent_id) if request.parent_id else None
        async with asyncio.timeout(65):
            history = await load_series(request.symbol, request.market, request.timeframe, 390)
            definition = await prepare_from_prompt(user, request, history, prior)
            _save(user.id, definition, device=user.session_id)
            return definition
    finally:
        _generating.discard(user.id)


async def install_example(user: SessionUser, request: ChartContext) -> GeneratedIndicator:
    return await _install(user, request, EXAMPLE, "example")


async def install_manual(user: SessionUser, request) -> GeneratedIndicator:
    if user.id in _generating or len(_generating) >= 4:
        raise GenerationBusy("A script is already being saved; retry shortly")
    _generating.add(user.id)
    try:
        return await _install(user, request, request.draft, "manual")
    finally:
        _generating.discard(user.id)


async def calculate_saved(user: SessionUser, request: IndicatorCalculation) -> IndicatorPayload:
    definition = get_saved(user.id, request.indicator_id)
    params = validate_params(definition.manifest, request.params)
    options = {"adjustment": request.adjustment} if request.adjustment else {}
    series = await load_series(request.symbol, request.market, request.timeframe, request.count, **options)
    return _payload(definition, series.bars, await evaluate_definition(definition, series, params))


async def backtest(user: SessionUser, request: BacktestRequest):
    definition = get_saved(user.id, request.indicator_id)
    if not definition.has_strategy:
        raise ValueError("This indicator has no entry and exit rules")
    if not isinstance(instrument := parse_expression(request.symbol, request.market), Instrument):
        raise ValueError("A synthetic expression is not a tradable instrument")
    params = validate_params(definition.manifest, request.params)
    as_of = int(datetime.now(timezone.utc).timestamp() * 1000)
    options = {"adjustment": request.adjustment} if request.adjustment else {}
    series = await load_series(request.symbol, request.market, request.timeframe, request.count, fresh=True, **options)

    eligible = await asyncio.to_thread(confirmed_bars, series, (instrument.market,), as_of)
    if len(eligible) < 2:
        raise ValueError("At least two confirmed bars are required for a backtest")
    bars, bounds = zip(*eligible, strict=True)
    if any(bar.open <= 0 or bar.close <= 0 for bar in bars):
        raise ValueError("Strategy simulation requires positive tradable prices")
    history = series.model_copy(update={"bars": list(bars)})
    values = await evaluate_definition(definition, history, params)
    if not all(any(value is not None for value in values[rule]) for rule in ("entry", "exit")):
        raise ValueError("Not enough history to warm up the strategy's entry and exit rules")
    return simulate(request, history, list(bounds), values)
