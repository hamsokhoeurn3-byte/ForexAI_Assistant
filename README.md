import pypandoc

readme = r"""# Forex AI Trading Assistant

A Windows-based Forex and gold analysis assistant that sends market signals and reports to Telegram. It can add Gemini commentary, inspect news and economic events, backtest the strategy, simulate paper trades, and — when explicitly enabled — place orders on a **MetaTrader 5 demo account**.

> **Important:** This project is experimental software, not a proven profitable strategy and not financial advice. Automated trading can lose money. Keep it on a demo account while testing. Live trading is not part of the supported setup described here.

---

## 1. What is this project?

The Forex AI Trading Assistant is a Python application that brings several trading tools together:

- **Market data:** gets price candles and market information from MetaTrader 5 (MT5), or from Twelve Data when configured.
- **Signal engine:** calculates technical indicators and applies the project's strategy rules to closed candles.
- **Gemini commentary:** optionally asks Google's Gemini model to explain or comment on an analysis. Gemini commentary is supplementary; it does not choose or authorize trades.
- **Global news context:** caches deduplicated RSS headlines, requests cautious structured Gemini interpretations when configured, and applies a small quality penalty for fresh, high-confidence opposing coverage. Calendar blackout and broker checks remain separate gates.
- **News and economic-event checks:** checks the project's configured news/economic-event sources and can block a trade around high-impact events.
- **Backtesting:** applies the strategy to historical candles to show how its rules would have behaved in the selected historical period.
- **Paper trading:** records simulated trades without sending orders to a broker.
- **Demo trading:** can send orders through MT5 only when the demo-trading safeguards and confirmation requirements allow it.
- **Telegram interface:** lets the owner request signals, analysis, reports, and permitted trading actions from Telegram.

The application runs on your computer. Telegram is the remote control and notification channel; it is not where the strategy or broker connection runs.

## 2. How the system works

The normal signal flow is:

1. The Python application starts and loads settings from `.env`.
2. It validates the configuration before starting the other services.
3. It connects to the selected market-data provider.
4. It retrieves candle data for the requested currency pair or gold symbol.
5. The data provider/analysis pipeline removes the currently forming candle so the strategy evaluates completed candles only.
6. The strategy calculates indicators and checks its entry conditions.
7. The application returns a signal and, when configured/requested, adds Gemini commentary and news context.
8. The Telegram bot sends the result to the authorized Telegram user.
9. If demo trading is enabled, an eligible trade must still pass the broker-side risk and order checks. A manual `/trade` request requires confirmation. Automatic trading is a separate opt-in setting.

### Main components

| Component | Responsibility |
|---|---|
| `main.py` | Application startup and service orchestration |
| `config.py` | Reads `.env` settings and validates configuration |
| `market/` | Market-data connections and provider handling |
| `analysis/` | Indicators and strategy/signal rules |
| `research/` | News and economic-event research/checks |
| `trading/` | Risk checks, broker execution and paper-trading logic |
| `telegram_bot/` | Telegram commands, confirmations and notifications |
| `storage/` | Local database and stored trade/baseline information |
| `tools/` | Backtesting and related utilities |
| `tests/` | Automated tests |

File names and responsibilities can evolve as the project changes. Use the current source code as the final authority.

## 3. Where does the information come from?

The assistant does not have one single source for everything. Different features use different sources:

| Information | Source | What it is used for |
|---|---|---|
| Live prices and candles | MetaTrader 5 terminal and the broker account selected in MT5, when `DATA_SOURCE=mt5` | Current market analysis and historical candles |
| Alternative market data | Twelve Data API, when `DATA_SOURCE=twelvedata` | Price/candle data without using MT5 for market data |
| Technical indicators | Calculated locally by this Python application from downloaded candles | EMA, RSI, MACD, ATR and other strategy inputs |
| Trading signals | The local rules in `analysis/strategy.py` | BUY/SELL/neutral signal decisions |
| News and economic events | The external provider(s) configured/implemented in `research/` | Market context and news blackout checks |
| AI explanations | Google Gemini API, when a Gemini API key is configured | Natural-language commentary on analysis |
| Account balance and positions | MetaTrader 5 and the connected broker account | Demo account checks, position management and account reports |
| Paper-trade records and daily baseline | The project's local SQLite database | Simulated trades, stored results and daily risk tracking |
| Telegram messages | Telegram Bot API | Commands, alerts, confirmations and reports |

### Important source distinctions

- **MT5 data is broker-specific.** Different brokers can have different symbol names, spreads, candle histories, server times and prices.
- **Twelve Data is a separate market-data provider.** Its prices and available symbols may differ from your MT5 broker. A Twelve Data data connection does not provide the MT5 broker-order connection.
- **Indicators are calculated by the project.** EMA, RSI, MACD and ATR are not supplied as trading decisions by Gemini.
- **The strategy is rule-based.** The signal comes from the configured technical conditions in `analysis/strategy.py`.
- **Gemini is commentary only.** It is not the source of market prices, does not override the strategy, and must not decide or send broker orders.
- **News/calendar availability depends on the implemented provider and its API access.** If the source is unavailable or the required event data cannot be checked, follow the application's safety response and do not bypass a news-related trade block.
- **Candle timestamps from MT5 use broker server time.** Do not assume they are Cambodia local time or UTC without checking the conversion used by the relevant code.

To identify the exact news/calendar provider, API endpoint, and data fields used by the current version, inspect the implementation in `research/` and its configuration. Do not assume a provider based only on a feature name.

## 4. What the strategy checks

The current example strategy uses technical indicators on completed candles.

| Style | Entry timeframe | Higher/trend timeframe | Stop-loss distance | Target |
|---|---:|---:|---:|---:|
| Scalp | 5 minutes | 15 minutes | 1.5 × ATR | 1.5R |
| Swing | 4 hours | 1 day | 2 × ATR | 2R |

A BUY setup requires the higher-timeframe trend to be upward, price above EMA20 and EMA20 above EMA50, MACD above its signal line, and RSI in the configured BUY range (currently 50–70).

A SELL setup uses the opposite conditions.

These are mechanical example rules, not a guarantee of future results. Review `analysis/strategy.py` before relying on any rule. Backtests can be affected by spread, slippage, missing data, broker time, and differences between historical simulation and real execution.

## 5. Requirements

| Requirement | Details |
|---|---|
| Operating system | Windows 10 or Windows 11 |
| Python | 64-bit Python compatible with the installed dependencies; this project has most recently been tested in the development environment with Python 3.14.11 |
| MetaTrader 5 | Required for MT5 market data and demo broker execution |
| MT5 demo account | Strongly recommended for integration testing |
| Telegram account | Required to control the bot |
| Telegram bot token | Created using `@BotFather` |
| Gemini API key | Optional; required only for Gemini commentary |
| Twelve Data API key | Required only if `DATA_SOURCE=twelvedata` |

Install Python from [python.org](https://www.python.org/). During installation, enable the option to add Python to PATH.

## 6. First-time setup on Windows

### Step 1 — Extract the project

Extract the project folder to a convenient location, for example:

```text
D:\PROJECTS\ForexAI_Assistant
```

Open PowerShell in that folder.

### Step 2 — Run the setup script

Double-click:

```text
setup_windows.bat
```

The setup script is intended to install the project's Python dependencies and prepare the local environment. Follow any prompts it displays.

If the script does not work, inspect `setup_windows.bat` and the error shown in the terminal rather than repeatedly reinstalling packages.

### Step 3 — Create the Telegram bot

1. Open Telegram and find `@BotFather`.
2. Send `/newbot`.
3. Follow the instructions and choose a bot name and username.
4. Copy the bot token.
5. Put it in `.env` as `TELEGRAM_BOT_TOKEN`.

Treat the token like a password. Never post it in a chat, screenshot, source file, or GitHub repository.

### Step 4 — Configure `.env`

Use the `.env` file created by the setup process. A typical configuration looks like this:

```dotenv
TELEGRAM_BOT_TOKEN=put_your_bot_token_here
TELEGRAM_USER_ID=0

GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.5-flash-lite

DATA_SOURCE=mt5
TWELVE_DATA_API_KEY=

MT5_LOGIN=0
MT5_PASSWORD=
MT5_SERVER=
MT5_PATH=
MT5_SYMBOL_SUFFIX=

PAIRS=EUR/USD,GBP/USD,USD/JPY,XAU/USD
MODES=scalp,swing

AUTO_ALERTS=true
SCAN_MINUTES=5
DAILY_REPORT_HOUR_UTC=13

TELEGRAM_GROUP_CHAT_ID=0
GROUP_SIGNAL_NOTIFICATIONS=false
SIGNAL_QUALITY_ENABLED=true
MIN_SIGNAL_QUALITY_SCORE=70
SIGNAL_EXPIRY_MINUTES=15
NEWS_POST_EVENT_BLACKOUT_MINUTES=15

ALLOW_DEMO_TRADING=false
RISK_PERCENT=0.25
SIZING_EQUITY_CAP=100
MAX_OPEN_TRADES=1
MAX_TRADES_PER_DAY=2
MAX_DAILY_LOSS_PERCENT=1
DAILY_PROFIT_TARGET_PERCENT=0.5
DAILY_PROFIT_LOCK_ENABLED=true
TRADING_TIMEZONE=Asia/Phnom_Penh
MAX_SPREAD_FRACTION_OF_STOP=0.15
NEWS_BLACKOUT_MINUTES=30
```

Order size uses the lower of MT5 account equity and `SIZING_EQUITY_CAP` (in the account currency). With these settings, the risk cap is 0.25% of at most 100 account-currency units per trade, with one bot-managed position open at a time. If the broker's minimum lot exceeds the risk cap, the order is rejected.

This is an example only. Keep your actual credentials private. Do not replace working values in your `.env` without understanding their purpose.

Group signal cards remain disabled until `TELEGRAM_GROUP_CHAT_ID` is set and `GROUP_SIGNAL_NOTIFICATIONS=true`. The configured `TELEGRAM_USER_ID` alone can approve or reject a group card. The deterministic 0–100 quality score is a filter, not a probability of winning. It combines six capped components: trend (25), momentum (20), market structure (15), volatility (15), spread (15), and news (10). RSI and MACD share one momentum cap to avoid assigning them separate full weights.

To configure group cards, add the bot to the intended group with permission to send messages, send `/groupid` in that group as the configured owner, put the returned chat ID in `TELEGRAM_GROUP_CHAT_ID`, and set `GROUP_SIGNAL_NOTIFICATIONS=true`. Keep the group feature disabled until this is configured. Group cards require the MT5 demo connection so live spread and execution checks can be evaluated.

**Safe initial settings:**
- Leave `ALLOW_DEMO_TRADING=false` until signals, Telegram, data and paper trading have been checked.
- Leave `AUTO_ALERTS=true` only if you want scheduled signal alerts.
- Do not enable automatic trading while first testing the bot.

### Step 5 — Prepare MetaTrader 5

If using `DATA_SOURCE=mt5`:

1. Install and open MetaTrader 5 from your broker.
2. Log in to a **demo account**, not a live account.
3. Keep the MT5 terminal open while the assistant runs.
4. Confirm the broker's symbol names in Market Watch.
5. If your broker uses a suffix (for example `EURUSDm`), set `MT5_SYMBOL_SUFFIX=m`. Use the suffix that your broker actually uses; do not copy the example unless it matches.
6. Confirm the account is a demo account.

If MT5 is installed in a non-standard location, configure `MT5_PATH` to the correct terminal executable if the application requires it.

### Step 6 — Start the assistant and identify your Telegram user ID

1. Double-click `run_windows.bat`, or use the manual start command below.
2. Open your Telegram bot and send `/start`.
3. Follow the bot's response/instructions to identify your numeric Telegram user ID.
4. Put that number in `TELEGRAM_USER_ID` in `.env`.
5. Save `.env`.
6. Stop the running application and start it again so the new setting is loaded.

The bot uses the configured Telegram user ID to restrict access. Do not leave the owner ID unset for normal operation.

### Step 7 — Check the installation

Double-click:

```text
check_windows.bat
```

Use the diagnostic output to identify missing dependencies or connection problems.

You can also run:

```powershell
py -c "import config; config.validate(); print('Configuration validation passed.')"
```

## 7. How to start and stop it

### Start using the Windows script

Double-click:

```text
run_windows.bat
```

Keep the terminal window open. The application and Telegram bot run while the process is running.

### Start manually

In PowerShell:

```powershell
cd D:\PROJECTS\ForexAI_Assistant
py main.py
```

If your installation uses a virtual environment, activate it first if required by your setup instructions.

### Stop

Use `Ctrl + C` in the PowerShell/terminal window running the application. Wait for it to stop cleanly.

Do not simply close the terminal while an order or database operation is in progress.

### Does it run 24/7?

No. With the current local setup, it runs only while:
- Your computer is powered on and awake.
- The Python process is running.
- The internet connection is available.
- Telegram and the selected market-data/broker services are reachable.
- MT5 is open and logged in when MT5 is used.

For always-on operation, a properly secured Windows VPS can be considered later. Do not move to a server until local demo integration tests are successful.

## 8. Telegram commands

The commands below describe the intended command set. The exact arguments and availability must match the current `telegram_bot/bot.py` implementation.

| Command | Purpose |
|---|---|
| `/start` | Start the bot and show its start/help response |
| `/signal EUR/USD scalp` | Request a signal for a pair and style |
| `/analyze EUR/USD` | Request analysis for both styles, with Gemini commentary when configured |
| `/news XAU/USD` | Request available news and economic-event context |
| `/market` | Show global headline coverage, source health, calendar events, and configured instrument summaries |
| `/backtest EUR/USD swing` | Run a historical strategy simulation |
| `/paper EUR/USD scalp` | Open a simulated paper trade |
| `/positions` | View paper positions |
| `/history [limit]` | View persisted bot-managed MT5 orders and available close results |
| `/close 1` | Close the specified paper position, if supported |
| `/trade EUR/USD scalp` | Request a demo trade; requires the bot's confirmation and safety checks |
| `/autotrade on` | Explicitly enable automatic demo trading, if allowed by configuration |
| `/account` | View account and bot-managed trade information |
| `/stop` | Stop automatic trading activity and clear pending confirmations |
| `/closeall` | Request closure of bot-managed positions; confirmation may be required |
| `/status` | View current bot settings/status |
| `/daily` | View daily equity limits, bot P/L, and lock/close status |
| `/sessions` | View Cambodia time, active centres, pair preferences, and signal-window status |

Send commands to the bot in a private Telegram chat. If the bot does not respond, check that `run_windows.bat`/`py main.py` is still running and inspect the terminal output.

## 9. Alerts and daily report

When automatic alerts are enabled, the application scans according to `SCAN_MINUTES` and can send an alert when a new setup is detected.

The daily report is scheduled using `DAILY_REPORT_HOUR_UTC`. For example, `13` means 13:00 UTC, which is 20:00 in Cambodia (UTC+7), provided the application is running at that time.

The session manager uses Sydney, Tokyo, London, and New York local time zones, including their DST rules. EUR/USD, GBP/USD, and XAU/USD prefer London/New York; USD/JPY prefers Tokyo/London. These are signal monitoring windows, not trade permission. Order previews and sends still require MT5 `order_check`, valid spread and price, news checks, risk sizing, and user approval. The installed MetaTrader5 Python package may not expose `symbol_info_session_trade`; when so, the bot reports broker hours as unverified in session telemetry and requires MT5 `order_check` to accept each proposed request.

Session windows use Sydney 07:00–16:00, Tokyo 09:00–18:00, London 08:00–17:00, and New York 08:00–17:00 in each centre's local time. The London/New York overlap is shown when both windows are active.

If the computer is asleep or the application is stopped, scheduled scans and reports will not run during that time.

Daily protection checks on every scan and before a demo order is approved or sent. Bot-only realized plus floating P/L reaching `DAILY_PROFIT_TARGET_PERCENT` locks new orders and attempts to close bot-managed positions. The target amount is calculated from beginning-of-day account equity. Account equity reaching `MAX_DAILY_LOSS_PERCENT` below the day's starting equity also locks orders and attempts to close bot-managed positions. The lock is stored in SQLite and stays active for that trading day; failed closes remain locked and are retried by later scans. `TRADING_TIMEZONE` sets the daily reset boundary. Use `/daily` to inspect current values. The monitor requires the bot and MT5 terminal to be running.

## 10. Paper trading, demo trading and live trading

These are different modes:

### Paper trading

- Simulates trades inside the application.
- Does not send an order to MT5.
- Uses the application's stored data/results.
- Useful for checking strategy flow and trade management.

### MT5 demo trading

- Sends orders to a broker's MT5 demo account.
- Uses virtual demo funds.
- Tests the broker connection and order workflow.
- Still requires careful monitoring: demo fills and market conditions may differ from live trading.

The project includes demo-account checks in `trading/broker.py`. Demo order execution also depends on the configuration and broker-side validation.

To enable demo order testing only after the rest of the system works:

1. Confirm MT5 is logged into a demo account.
2. Set `ALLOW_DEMO_TRADING=true` in `.env`.
3. Restart the application.
4. Enable Algo Trading in MT5 if required by the terminal.
5. Test one small, manually confirmed demo order.
6. Verify the order, stop-loss, take-profit and position in MT5.
7. Test closing a bot-managed demo position.

Automatic trading is a separate opt-in and should remain off during initial testing. Check the code's startup behavior and status command before relying on it.

### Live trading

Live trading uses real money. Do not use this project for live trading. The documented broker guard is intended to reject non-demo accounts, and passing unit tests does not prove that every real-world execution scenario is safe.

## 11. Risk controls

The current configuration and broker code include safeguards such as:

- Demo-account restriction for broker orders.
- Default risk of 0.5% per trade; configuration validation caps it at 2%.
- Maximum open-trade limit.
- Maximum trades per day.
- Daily loss limit.
- Spread-versus-stop filtering.
- High-impact news blackout where event data is available.
- Broker `order_check` validation before sending orders.
- Checks for missing ticks and invalid order/position values.
- Confirmation tokens for sensitive Telegram actions, with expiry and one-time-use behavior.

The exact effective behavior depends on the current source code and `.env`. Review `config.py` and `trading/broker.py` before changing risk settings.

Safeguards reduce certain risks; they do not eliminate market, software, connectivity, broker, or operational risk.

## 12. Backtesting and testing

### Run the test suite

Install test dependencies once, then run from the project folder:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -v
```

### Check Python compilation

```powershell
py -m compileall -q .
```

### Validate `.env`

```powershell
py -c "import config; config.validate(); print('Configuration validation passed.')"
```

A passing test suite confirms that the tested code paths behave as expected under the test conditions. Many unit tests use mocks/fakes; they do not prove that MT5, Telegram, Gemini, a news provider, or a broker will work in every real environment.

Backtest results are historical simulations, not forecasts or guarantees.
Use `/qualitytest EUR/USD scalp` in Telegram for an exploratory baseline-versus-score-filter comparison across chronological validation windows. It uses typical-spread assumptions and treats historical news as clear; it cannot establish profitability.

## 13. Alternative market data: Twelve Data

If MT5 is not being used as the market-data source:

1. Set `DATA_SOURCE=twelvedata`.
2. Set `TWELVE_DATA_API_KEY` to your own Twelve Data API key.
3. Restart the application.
4. Check the provider's current plan limits and symbol coverage.

With Twelve Data, the application can use its supported price-data and signal/paper-trading features. **Twelve Data does not replace MT5 for broker order execution.** Demo broker orders still require MT5 and a connected demo account.

API request limits, free-plan allowances, symbol availability and pricing can change. Check the current Twelve Data account dashboard and documentation rather than relying on fixed limits in this README.

## 14. Troubleshooting

| Problem | What to check |
|---|---|
| Telegram bot does not reply | Confirm the Python process is running; check terminal output; verify `TELEGRAM_BOT_TOKEN` and `TELEGRAM_USER_ID`; restart after `.env` changes |
| Bot says not authorized | Check that `TELEGRAM_USER_ID` is your numeric Telegram user ID, not your display name or username |
| Cannot connect to MT5 | Open MT5, log in to the demo account, check internet access and `MT5_PATH` |
| MT5 symbol not found | Check the exact broker symbol and `MT5_SYMBOL_SUFFIX` |
| No signal appears | Check market hours, selected pair/style, available candle history, provider connection and strategy conditions |
| Gemini error | Check the API key, configured model name, quota and current service availability; Gemini is optional |
| News/calendar unavailable | Check the news provider's configuration, network access and API limits; do not bypass a news safety block |
| Demo order rejected | Check demo-account status, MT5 Algo Trading permission, symbol trading hours, volume/lot constraints, spread, margin and terminal error output |
| Bot stops after closing terminal | Expected for a local process; keep the terminal running or later configure a secured always-on host |
| Configuration validation fails | Read the exact setting named in the error and correct its value in `.env`; restart after saving |

## 15. Security

- Never share `.env`.
- Never commit `.env` or paste tokens/passwords into AI chats.
- Keep Telegram bot token, Gemini key, Twelve Data key and MT5 credentials private.
- Keep Telegram access restricted to your own numeric user ID.
- Do not run unknown scripts or commands suggested by an AI without reviewing them.
- Keep backup files until you have reviewed and approved their removal.
- Do not stage, commit, push, or delete files unless you intend to do so.

## 16. Current development status

The latest reported local verification for this project:

- Python compilation completed successfully.
- Configuration validation passed.
- **28 automated tests passed.**
- `git diff --check` passed.
- Six tracked source files were modified and reviewed.
- Six untracked backup files were retained.
- No files were staged or committed in that verification.

These results describe that development checkpoint only. Run the checks again after making further changes.

## 17. Recommended next steps

1. Run the application locally and confirm `/start` responds.
2. Test `/signal`, `/analyze`, `/news` and `/backtest`.
3. Test paper trading and position management.
4. Confirm the MT5 demo connection and account identity.
5. Test one manually confirmed demo order and verify its stop-loss and take-profit in MT5.
6. Test closing a bot-managed demo position.
7. Review logs and daily risk behavior over an extended demo period.
8. Consider VPS hosting only after the local demo workflow is stable.

**Keep the system on demo. Do not use real funds based only on successful unit tests or backtest results.**
"""

path = "/mnt/data/README_ForexAI_Assistant.md"
pypandoc.convert_text(readme, "md", format="md", outputfile=path, extra_args=["--standalone"])
print(path)
