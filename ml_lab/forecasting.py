import math
import time
#from .models import Forecast, ForecastResult, VolForecast, VolForecastResult
#from .registry import VOL_ALGO, RegistryError, load_version
#from .volatility import pinball, predict_bundle

from django.db.models import Count, F

from .models import (Forecast, ForecastResult, OhlcForecast, OhlcHorizonResult,
                     VolForecast, VolForecastResult)
from .ohlc import build_horizons, score_horizon
from .registry import OHLC_ALGO, VOL_ALGO, RegistryError, load_version
from .volatility import pinball, predict_bundle
import numpy as np
from django.db import IntegrityError, transaction

from intelligence import indicators as ind
from intelligence.engine import load_candles
from intelligence.scanner import STEP
from market_data.models import Candle, Tick

from .evaluate import CLASSES
from .experiment import _align
from .features import FEATURE_COLUMNS, build_features
from .models import Forecast, ForecastResult
from .registry import RegistryError, load_version

MAX_EXTRA_STEPS = 2     # same gap tolerance as the training labels
MAX_STALE_STEPS = 5
LOOKBACK = 50
MIN_CANDLES = 120


class ForecastError(Exception):
    """A forecast was refused for a stated reason."""


def current_spread(symbol, now):
    t = Tick.objects.filter(symbol=symbol).order_by("-epoch").first()
    return float(t.ask - t.bid) if t and now - t.epoch <= 30 else None


def make_forecast(mv, now_epoch=None, allow_research=False):
    now = int(now_epoch or time.time())
    if mv.stage == "retired":
        raise ForecastError("Model is retired.")
    research = mv.stage != "production"
    if research and not allow_research:
        raise ForecastError(
            f"Model is {mv.stage}. Research forecasts must be requested explicitly.")
    try:
        bundle = load_version(mv)
    except RegistryError as exc:
        raise ForecastError(str(exc))
    if list(bundle["features"]) != FEATURE_COLUMNS:
        raise ForecastError("Model features do not match the current feature code.")

    dv = mv.dataset
    step = STEP[dv.timeframe]
    df = load_candles(dv.symbol, dv.timeframe, 500)
    if len(df) < MIN_CANDLES:
        raise ForecastError(f"Only {len(df)} stored candles; need {MIN_CANDLES}.")
    base_time = int(df["open_time"].iloc[-1])
    age = now - (base_time + step)
    if age > MAX_STALE_STEPS * step:
        raise ForecastError(f"Latest stored candle closed {round(age / 60)} min ago. "
                            "Data is stale or the market is closed.")
    recent_gaps = df["open_time"].tail(LOOKBACK + 1).diff().dropna()
    if (recent_gaps > (1 + MAX_EXTRA_STEPS) * step).any():
        raise ForecastError("Gap in the last 50 candles; features would be unreliable.")
    if Forecast.objects.filter(model_version=mv, base_time=base_time).exists():
        return None  # this candle was already forecast

    feats = build_features(df).iloc[-1]
    x = feats.to_numpy(dtype=float)
    atr = float(ind.atr(df).iloc[-1])
    if np.isnan(x).any() or not atr > 0:
        raise ForecastError("Features or ATR are unavailable for the latest candle.")
    proba = _align(np.array(bundle["classes"]),
                   bundle["model"].predict_proba(x.reshape(1, -1)))[0]
    adx = feats["adx_14"]
    try:
        with transaction.atomic():
            return Forecast.objects.create(
                model_version=mv, mode="research" if research else "production",
                stage_at_forecast=mv.stage, symbol=dv.symbol, timeframe=dv.timeframe,
                horizon=dv.horizon, k=dv.k, base_time=base_time,
                base_close=float(df["close"].iloc[-1]), atr_base=atr,
                adx_base=None if np.isnan(adx) else float(adx),
                spread=current_spread(dv.symbol, now),
                prob_down=float(proba[0]), prob_flat=float(proba[1]),
                prob_up=float(proba[2]), predicted=int(CLASSES[proba.argmax()]),
                confidence=float(proba.max()),
                baseline_momentum=int(np.sign(feats["ret_1"])))
    except IntegrityError:
        return None


def _result(f, **kw):
    return ForecastResult.objects.create(forecast=f, **kw)


def evaluate_pending(now_epoch=None):
    """Match forecasts with the real candles that followed. Uses the same rule as
    the training labels: the horizon-th stored candle after the base candle."""
    now = int(now_epoch or time.time())
    counts = {"evaluated": 0, "void": 0, "pending": 0}
    for f in Forecast.objects.filter(result__isnull=True).order_by("base_time"):
        step = STEP[f.timeframe]
        nxt = list(Candle.objects.filter(
            symbol=f.symbol, timeframe=f.timeframe,
            open_time__gt=f.base_time, open_time__lte=now)
            .order_by("open_time").values("open_time", "close")[:f.horizon])
        if len(nxt) == f.horizon:
            tgt = nxt[-1]
            extra = (tgt["open_time"] - f.base_time) / step - f.horizon
            if extra > MAX_EXTRA_STEPS:
                _result(f, status="void",
                        reason=f"Data gap: target candle came {extra:.0f} candles later than expected.")
                counts["void"] += 1
                continue
            close = float(tgt["close"])
            ratio = (close - f.base_close) / f.atr_base
            actual = 1 if ratio > f.k else -1 if ratio < -f.k else 0
            fwd = math.log(close / f.base_close)
            net = (f.predicted * fwd - f.spread / f.base_close
                   if f.predicted != 0 and f.spread is not None else None)
            _result(f, status="evaluated", target_time=int(tgt["open_time"]),
                    target_close=close, fwd_ret=fwd, actual=actual,
                    correct=(f.predicted == actual),
                    baseline_correct=(f.baseline_momentum == actual), net_ret=net)
            counts["evaluated"] += 1
        elif now >= f.base_time + (f.horizon + MAX_STALE_STEPS + 1) * step:
            _result(f, status="void", reason="Not enough later candles were stored.")
            counts["void"] += 1
        else:
            counts["pending"] += 1
    return counts

def make_vol_forecast(mv, now_epoch=None, allow_research=False):
    now = int(now_epoch or time.time())
    if mv.algorithm != VOL_ALGO:
        raise ForecastError("Not a volatility model.")
    if mv.stage == "retired":
        raise ForecastError("Model is retired.")
    research = mv.stage != "production"
    if research and not allow_research:
        raise ForecastError(
            f"Model is {mv.stage}. Research forecasts must be requested explicitly.")
    try:
        bundle = load_version(mv)
    except RegistryError as exc:
        raise ForecastError(str(exc))
    if list(bundle["features"]) != FEATURE_COLUMNS:
        raise ForecastError("Model features do not match the current feature code.")

    dv = mv.dataset
    step = STEP[dv.timeframe]
    df = load_candles(dv.symbol, dv.timeframe, 500)
    if len(df) < MIN_CANDLES:
        raise ForecastError(f"Only {len(df)} stored candles; need {MIN_CANDLES}.")
    base_time = int(df["open_time"].iloc[-1])
    age = now - (base_time + step)
    if age > MAX_STALE_STEPS * step:
        raise ForecastError(f"Latest stored candle closed {round(age / 60)} min ago. "
                            "Data is stale or the market is closed.")
    recent_gaps = df["open_time"].tail(LOOKBACK + 1).diff().dropna()
    if (recent_gaps > (1 + MAX_EXTRA_STEPS) * step).any():
        raise ForecastError("Gap in the last 50 candles; features would be unreliable.")
    if VolForecast.objects.filter(model_version=mv, base_time=base_time).exists():
        return None

    feats = build_features(df).iloc[-1]
    x = feats.to_numpy(dtype=float)
    atr = float(ind.atr(df).iloc[-1])
    if np.isnan(x).any() or not atr > 0:
        raise ForecastError("Features or ATR are unavailable for the latest candle.")
    q, b = predict_bundle(bundle, x, (base_time % 86400) // 3600)
    adx = feats["adx_14"]
    try:
        with transaction.atomic():
            return VolForecast.objects.create(
                model_version=mv, mode="research" if research else "production",
                stage_at_forecast=mv.stage, symbol=dv.symbol, timeframe=dv.timeframe,
                horizon=dv.horizon, base_time=base_time,
                base_close=float(df["close"].iloc[-1]), atr_base=atr,
                adx_base=None if np.isnan(adx) else float(adx),
                q10=float(q[0]), q50=float(q[1]), q90=float(q[2]),
                b10=float(b[0]), b50=float(b[1]), b90=float(b[2]))
    except IntegrityError:
        return None


def evaluate_vol_pending(now_epoch=None):
    now = int(now_epoch or time.time())
    counts = {"evaluated": 0, "void": 0, "pending": 0}
    taus = (0.1, 0.5, 0.9)
    for f in VolForecast.objects.filter(result__isnull=True).order_by("base_time"):
        step = STEP[f.timeframe]
        nxt = list(Candle.objects.filter(
            symbol=f.symbol, timeframe=f.timeframe, open_time__gt=f.base_time)
            .order_by("open_time").values("open_time", "high", "low")[:f.horizon])
        if len(nxt) == f.horizon:
            extra = (nxt[-1]["open_time"] - f.base_time) / step - f.horizon
            if extra > MAX_EXTRA_STEPS:
                VolForecastResult.objects.create(
                    forecast=f, status="void",
                    reason=f"Data gap: target candle came {extra:.0f} candles later than expected.")
                counts["void"] += 1
                continue
            rng = max(float(c["high"]) for c in nxt) - min(float(c["low"]) for c in nxt)
            y = rng / f.atr_base
            q, b = (f.q10, f.q50, f.q90), (f.b10, f.b50, f.b90)
            pm = float(np.mean([pinball(np.array([y]), np.array([qq]), t)[0]
                                for qq, t in zip(q, taus)]))
            pb = float(np.mean([pinball(np.array([y]), np.array([bb]), t)[0]
                                for bb, t in zip(b, taus)]))
            VolForecastResult.objects.create(
                forecast=f, status="evaluated", actual_ratio=y, actual_range_price=rng,
                inside_interval=bool(f.q10 <= y <= f.q90), pinball_model=pm,
                pinball_baseline=pb, abs_err_model=abs(y - f.q50),
                abs_err_baseline=abs(y - f.b50))
            counts["evaluated"] += 1
        elif now > f.base_time + (f.horizon + MAX_EXTRA_STEPS + 1) * step:
            VolForecastResult.objects.create(
                forecast=f, status="void", reason="Not enough later candles were stored.")
            counts["void"] += 1
        else:
            counts["pending"] += 1
    return counts

def make_ohlc_forecast(mv, now_epoch=None, allow_research=False):
    now = int(now_epoch or time.time())
    if mv.algorithm != OHLC_ALGO:
        raise ForecastError("Not an OHLC model.")
    if mv.stage == "retired":
        raise ForecastError("Model is retired.")
    research = mv.stage != "production"
    if research and not allow_research:
        raise ForecastError(
            f"Model is {mv.stage}. Research forecasts must be requested explicitly.")
    try:
        bundle = load_version(mv)
    except RegistryError as exc:
        raise ForecastError(str(exc))
    if list(bundle["features"]) != FEATURE_COLUMNS:
        raise ForecastError("Model features do not match the current feature code.")

    dv = mv.dataset
    step = STEP[dv.timeframe]
    df = load_candles(dv.symbol, dv.timeframe, 500)
    if len(df) < MIN_CANDLES:
        raise ForecastError(f"Only {len(df)} stored candles; need {MIN_CANDLES}.")
    base_time = int(df["open_time"].iloc[-1])
    age = now - (base_time + step)
    if age > MAX_STALE_STEPS * step:
        raise ForecastError(f"Latest stored candle closed {round(age / 60)} min ago. "
                            "Data is stale or the market is closed.")
    recent_gaps = df["open_time"].tail(LOOKBACK + 1).diff().dropna()
    if (recent_gaps > (1 + MAX_EXTRA_STEPS) * step).any():
        raise ForecastError("Gap in the last 50 candles; features would be unreliable.")
    if OhlcForecast.objects.filter(model_version=mv, base_time=base_time).exists():
        return None

    feats = build_features(df).iloc[-1]
    x = feats.to_numpy(dtype=float)
    atr = float(ind.atr(df).iloc[-1])
    if np.isnan(x).any() or not atr > 0:
        raise ForecastError("Features or ATR are unavailable for the latest candle.")
    horizons = build_horizons(bundle, x, (base_time % 86400) // 3600)
    adx = feats["adx_14"]
    try:
        with transaction.atomic():
            return OhlcForecast.objects.create(
                model_version=mv, mode="research" if research else "production",
                stage_at_forecast=mv.stage, symbol=dv.symbol, timeframe=dv.timeframe,
                horizon=bundle["horizons"], base_time=base_time,
                base_close=float(df["close"].iloc[-1]), atr_base=atr,
                adx_base=None if np.isnan(adx) else float(adx), horizons=horizons)
    except IntegrityError:
        return None


def evaluate_ohlc_pending(now_epoch=None):
    """Evaluate each horizon on its own as soon as its candle exists."""
    now = int(now_epoch or time.time())
    counts = {"evaluated": 0, "void": 0, "pending": 0}
    open_fc = (OhlcForecast.objects.annotate(done=Count("results"))
               .filter(done__lt=F("horizon")).order_by("base_time"))
    for f in open_fc:
        step = STEP[f.timeframe]
        have = set(f.results.values_list("h", flat=True))
        nxt = list(Candle.objects.filter(
            symbol=f.symbol, timeframe=f.timeframe, open_time__gt=f.base_time)
            .order_by("open_time").values("open_time", "open", "high", "low", "close")[:f.horizon])
        for h in range(1, f.horizon + 1):
            if h in have:
                continue
            if len(nxt) >= h:
                c = nxt[h - 1]
                extra = (c["open_time"] - f.base_time) / step - h
                if extra > MAX_EXTRA_STEPS:
                    OhlcHorizonResult.objects.create(
                        forecast=f, h=h, status="void",
                        reason=f"Data gap: this candle came {extra:.0f} candles later than expected.")
                    counts["void"] += 1
                else:
                    OhlcHorizonResult.objects.create(
                        forecast=f, h=h, status="evaluated", target_time=int(c["open_time"]),
                        detail=score_horizon(f.base_close, f.atr_base, f.horizons[h - 1], c))
                    counts["evaluated"] += 1
            elif now > f.base_time + (h + MAX_EXTRA_STEPS + 1) * step:
                OhlcHorizonResult.objects.create(
                    forecast=f, h=h, status="void", reason="Not enough later candles were stored.")
                counts["void"] += 1
            else:
                counts["pending"] += 1
    return counts