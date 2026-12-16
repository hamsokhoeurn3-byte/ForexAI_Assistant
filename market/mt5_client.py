"""One shared, thread-safe connection to the MetaTrader 5 terminal (Windows only)."""
import threading

import config

LOCK = threading.RLock()


class MT5Error(RuntimeError):
    pass


def connect():
    """Return the MetaTrader5 module, connected and logged in."""
    try:
        import MetaTrader5 as mt5
    except ImportError as exc:
        raise MT5Error("MetaTrader5 package is not installed (it works on Windows only).") from exc
    with LOCK:
        if mt5.terminal_info() is not None and mt5.account_info() is not None:
            return mt5
        kwargs = {}
        if config.MT5_LOGIN:
            kwargs = {"login": config.MT5_LOGIN, "password": config.MT5_PASSWORD,
                      "server": config.MT5_SERVER}
        args = [config.MT5_PATH] if config.MT5_PATH else []
        if not mt5.initialize(*args, **kwargs):
            raise MT5Error(f"Cannot connect to MT5: {mt5.last_error()}. Open MT5 and log in.")
    return mt5


def broker_symbol(pair):
    return pair.replace("/", "") + config.MT5_SYMBOL_SUFFIX
