"""Flow agent: a 1-7 day directional view from price, volume and positioning.

Inputs: daily bars (MARKET_BARS) and live snapshots (MARKET_SNAPSHOT).
Output: FlowSignal with ``bias`` in [-1, 1], the signed contribution of each
term, and an anomaly severity (a risk input only).

Terms and their signs (see README "Research notes" for sources):

* reversal: 5-day return, vol-scaled (z). Single-stock returns over about a week
  tend to REVERSE, not continue (Lehmann 1990). The reversal is stronger when the
  move came on high volume (Avramov, Chordia & Goyal 2006), so the term is
  ``-tanh(z/2)`` amplified by abnormal volume. ``FlowParams.momentum_sign = +1``
  switches it to trend-following.
* volume: abnormally high (low) volume predicts appreciation (depreciation),
  most when it does NOT come with a large return (Gervais, Kaniel & Mingelgrin
  2001). So the term is ``+tanh(log volume ratio)``, damped by |z|.
* funding: crowding is contrarian, but the evidence is weak and asymmetric.
  Negative extremes are followed by bounces, positive extremes much less
  (2026 BTC-perp study). Positive funding gets half weight. Rising open
  interest amplifies the term (positioning build-up).
* basis: funding exists to pull mark toward spot (He, Manela, Ross & von Wachter),
  so a premium is mean-reverting. Ignored when the oracle is stale, because equity
  oracles freeze while the underlying market is closed, and the gap is then price
  discovery, not mispricing.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from src.adapters.types import Bar, MarketSnapshot
from src.agents.anomaly import AnomalyParams, AnomalyResult, detect, volume_ratio
from src.agents.base import Agent
from src.bus.bus import MessageBus
from src.bus.messages import FlowSignal, MarketBars, Message, MsgType
from src.clock import Clock


@dataclass(frozen=True)
class FlowParams:
    horizon_days: int = 5
    momentum_days: int = 5
    vol_lookback: int = 20
    momentum_sign: int = -1  # -1 = weekly reversal (default), +1 = trend following
    w_reversal: float = 0.35
    w_volume: float = 0.20
    w_funding: float = 0.30
    w_basis: float = 0.15
    funding_scale_apr: float = 0.50
    positive_funding_weight: float = 0.5  # asymmetric: positive extremes predict less
    basis_scale_bps: float = 50.0
    oi_lookback_hours: float = 24.0
    oi_scale_pct: float = 10.0
    oracle_stale_sec: float = 900.0
    extreme_funding_apr: float = 1.0
    large_basis_bps: float = 150.0
    oi_spike_pct: float = 25.0


def _clamp(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def price_features(bars: list[Bar], now: datetime, p: FlowParams) -> dict[str, float | None]:
    """5-day return, vol-scaled z, and the last *complete* day's volume ratio."""
    out: dict[str, float | None] = {"momentum_5d": None, "momentum_z": None, "volume_ratio": None}
    closes = [b.close for b in bars if b.close > 0]
    if len(closes) > p.momentum_days:
        out["momentum_5d"] = closes[-1] / closes[-1 - p.momentum_days] - 1.0
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(max(1, len(closes) - p.vol_lookback), len(closes))]
        if len(rets) >= 5:
            mu = sum(rets) / len(rets)
            sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1))
            if sd > 0:
                out["momentum_z"] = math.log(1 + out["momentum_5d"]) / (sd * math.sqrt(p.momentum_days))
    if bars:
        last = len(bars) - 1
        if bars[last].ts.date() == now.date() and last >= 1:  # today's bar is still partial
            last -= 1
        out["volume_ratio"] = volume_ratio(bars, last, p.vol_lookback)
    return out


def directional_view(snap: MarketSnapshot, feats: dict[str, float | None], oi_change_pct: float,
                     p: FlowParams) -> tuple[float, dict[str, float], list[str]]:
    flags: list[str] = []
    comp: dict[str, float] = {}
    z, vr = feats.get("momentum_z"), feats.get("volume_ratio")
    vol_amp = _clamp(math.log(vr) / math.log(3), 0.0, 1.0) if vr else 0.0

    if z is not None:
        comp["reversal"] = p.w_reversal * _clamp(p.momentum_sign * math.tanh(z / 2) * (1 + 0.5 * vol_amp))
    else:
        flags.append("no_bars")
    if vr is not None:
        damp = 1.0 - min(1.0, abs(z) / 2) if z is not None else 0.5
        comp["volume"] = p.w_volume * math.tanh(math.log(vr)) * damp

    apr = snap.funding_apr
    f = -math.tanh(apr / p.funding_scale_apr)
    if apr > 0:
        f *= p.positive_funding_weight
    f *= 1 + 0.5 * _clamp(oi_change_pct / p.oi_scale_pct, 0.0, 1.0)
    comp["funding"] = p.w_funding * _clamp(f)

    age = snap.oracle_age_sec()
    if age is not None and age > p.oracle_stale_sec:
        flags.append("oracle_stale")
    else:
        comp["basis"] = p.w_basis * -math.tanh(snap.basis_bps / p.basis_scale_bps)

    if abs(apr) >= p.extreme_funding_apr:
        flags.append("extreme_funding")
    if abs(snap.basis_bps) >= p.large_basis_bps:
        flags.append("large_basis")
    if abs(oi_change_pct) >= p.oi_spike_pct:
        flags.append("oi_spike")
    return _clamp(sum(comp.values())), {k: round(v, 5) for k, v in comp.items()}, flags


class FlowAgent(Agent):
    name = "flow"

    def __init__(self, bus: MessageBus, clock: Clock, params: FlowParams | None = None,
                 anomaly_params: AnomalyParams | None = None) -> None:
        super().__init__(bus, clock)
        self.p = params or FlowParams()
        self.anomaly_params = anomaly_params or AnomalyParams()
        self.bars: dict[str, list[Bar]] = {}
        self.anomaly: dict[str, AnomalyResult] = {}
        self._oi: dict[str, deque[tuple[datetime, float]]] = {}
        bus.subscribe(MsgType.MARKET_BARS, self.on_bars)
        bus.subscribe(MsgType.MARKET_SNAPSHOT, self.on_snapshot)

    def on_bars(self, msg: Message) -> None:
        mb: MarketBars = msg.parse()
        bars = [Bar.from_dict(b) for b in mb.bars]
        self.bars[mb.symbol] = bars
        self.anomaly[mb.symbol] = detect(bars, self.anomaly_params)

    def on_snapshot(self, msg: Message) -> None:
        snap: MarketSnapshot = msg.parse()
        self.emit(self.compute(snap), correlation_id=msg.id)

    def _oi_change(self, snap: MarketSnapshot) -> float:
        hist = self._oi.setdefault(snap.symbol, deque())
        hist.append((snap.ts, snap.open_interest))
        cutoff = snap.ts - timedelta(hours=self.p.oi_lookback_hours)
        while len(hist) > 1 and hist[0][0] < cutoff:
            hist.popleft()
        oi0 = hist[0][1]
        return (snap.open_interest / oi0 - 1.0) * 100 if oi0 > 0 else 0.0

    def compute(self, snap: MarketSnapshot) -> FlowSignal:
        oi_chg = self._oi_change(snap)
        feats = price_features(self.bars.get(snap.symbol, []), snap.ts, self.p)
        bias, comp, flags = directional_view(snap, feats, oi_chg, self.p)
        an = self.anomaly.get(snap.symbol, AnomalyResult(0.0, ["no_bars"]))
        return FlowSignal(
            symbol=snap.symbol, bias=round(bias, 4), funding_apr=round(snap.funding_apr, 6),
            basis_bps=round(snap.basis_bps, 3), oi_change_pct=round(oi_chg, 4), open_interest=snap.open_interest,
            mark=snap.mark, oracle=snap.oracle, as_of=snap.ts.isoformat(), flags=flags,
            horizon_days=self.p.horizon_days,
            momentum_5d=None if feats["momentum_5d"] is None else round(feats["momentum_5d"], 6),
            momentum_z=None if feats["momentum_z"] is None else round(feats["momentum_z"], 4),
            volume_ratio=None if feats["volume_ratio"] is None else round(feats["volume_ratio"], 4),
            anomaly_severity=an.severity, anomaly_flags=an.flags, components=comp,
        )
