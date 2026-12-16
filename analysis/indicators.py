import pandas as pd


def add_indicators(df):
    out = df.copy()
    close = out["close"]
    for span in (20, 50, 200):
        out[f"ema{span}"] = close.ewm(span=span, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    total = gain + loss
    out["rsi"] = (100 * gain / total.where(total != 0)).where(total != 0, 50).where(total.notna())

    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    out["macd"] = macd
    out["macd_signal"] = macd.ewm(span=9, adjust=False).mean()

    mid = close.rolling(20).mean()
    deviation = close.rolling(20).std()
    out["bb_upper"] = mid + 2 * deviation
    out["bb_lower"] = mid - 2 * deviation

    previous = close.shift(1)
    true_range = pd.concat([out["high"] - out["low"], (out["high"] - previous).abs(),
                            (out["low"] - previous).abs()], axis=1).max(axis=1)
    out["atr"] = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    out["support"] = out["low"].rolling(50, min_periods=20).min()
    out["resistance"] = out["high"].rolling(50, min_periods=20).max()
    return out
