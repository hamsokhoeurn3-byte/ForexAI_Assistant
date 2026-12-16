# Forex AI Trading Assistant

Forex and gold signals on Telegram, with Gemini commentary, news, backtest,
paper trading and optional automated trading on a **demo** account.

> Not financial advice. The strategy is a simple example and has not been proven
> profitable. Most retail Forex traders lose money. Test on demo first.

## What you need
| Item | Where | Needed? |
|---|---|---|
| Windows 10/11 PC | | Yes |
| Python 3.11 - 3.13 (64-bit) | python.org, tick "Add Python to PATH" | Yes |
| MetaTrader 5 + demo account | from a broker that accepts you | Yes (recommended data source) |
| Telegram bot token | @BotFather in Telegram | Yes |
| Gemini API key | aistudio.google.com/apikey | For AI commentary |

## Setup (5 steps)
1. **Extract** the ZIP, for example to `D:\PERSONAL\ForexAI_Assistant`.
2. **Double-click `setup_windows.bat`.** It installs everything and opens `.env`.
3. **Telegram:** in @BotFather send `/newbot`, copy the token into
   `TELEGRAM_BOT_TOKEN`. Paste your Gemini key into `GEMINI_API_KEY`. Save.
4. **MT5:** open MetaTrader 5, log in to your **demo** account and leave it open.
   If your broker's symbols look like `EURUSDm`, set `MT5_SYMBOL_SUFFIX=m`.
5. **Double-click `run_windows.bat`**, send `/start` to your bot, copy the user ID
   it shows into `TELEGRAM_USER_ID`, save, close the window and run it again.

Double-click `check_windows.bat` at any time to see which part is not working.

## Telegram commands
| Command | Does |
|---|---|
| `/signal EUR/USD scalp` | Current signal (`scalp` or `swing`) |
| `/analyze EUR/USD` | Both styles + Gemini commentary |
| `/news XAU/USD` | High-impact events and headlines |
| `/backtest EUR/USD swing` | Test the rules on history |
| `/paper EUR/USD scalp` | Open a simulated trade |
| `/positions`, `/close 1` | Paper trades and results |
| `/trade EUR/USD scalp` | Demo order after you press Confirm |
| `/autotrade on` | Bot places demo orders by itself |
| `/account` | Demo balance and bot trades |
| `/stop`, `/closeall` | Stop auto trading / close bot trades |
| `/status` | Bot settings |

The bot also scans every 5 minutes, alerts when a new setup appears, and sends a
daily report (20:00 Cambodia time).

## The strategy
| Style | Entry candles | Trend candles | Stop | Target |
|---|---|---|---|---|
| Scalp | 5 min | 15 min | 1.5 x ATR | 1.5R |
| Swing | 4 hour | 1 day | 2 x ATR | 2R |

BUY needs: higher timeframe up, price > EMA20 > EMA50, MACD above its signal
line, RSI 50-70. SELL is the opposite. Edit `analysis/strategy.py` to change it.
Only closed candles are used. Candle times from MT5 are broker server time.

## Demo trading
Set `ALLOW_DEMO_TRADING=true`, restart, switch on **Algo Trading** in MT5, then use
`/trade` or `/autotrade on`. Auto trading is always OFF after a restart.

Safety rules in `trading/broker.py`:
- refuses any account that is not a demo account
- risks 0.5% per trade (settings cannot go above 2%), with stop loss and take profit
- max 2 open trades, 1 per pair, 5 per day; stops at 2% daily loss
- skips wide spreads, moved prices and high-impact news (30 minutes)
- Gemini never decides or sends an order

Before real money: run demo for at least 1-3 months and compare the results with
the backtest. Live trading is not included.

## No MetaTrader 5?
Set `DATA_SOURCE=twelvedata` and add `TWELVE_DATA_API_KEY`. Signals and paper
trading work; broker orders do not. The free plan allows 8 requests per minute and
800 per day, so use `SCAN_MINUTES=15`, fewer pairs, and remove `XAU/USD` if your
plan does not include gold.

## Problems
| Message | Fix |
|---|---|
| Cannot connect to MT5 | Open MT5 and log in; set `MT5_PATH` to `terminal64.exe` if needed |
| MT5 has no symbol | Check `MT5_SYMBOL_SUFFIX` |
| Gemini error 404 / 429 | Change `GEMINI_MODEL` or wait for your quota |
| Economic calendar unavailable | No demo orders until it works again |
| Bot says Not authorised | Check `TELEGRAM_USER_ID` |

The bot runs only while your PC is on and awake. For 24/7 use, run it on a
Windows VPS. Never share `.env` or upload it to GitHub.
