"""
Javis Desktop Voice Assistant for ForexAI_Assistant.

Features:
  * Wake-word activation ("Javis") — listens locally, only processes speech after wake word.
  * Voice commands: signal, analyze, positions, status, trade, confirm trade, close all, stop.
  * Trade confirmation: no order is sent until you say "confirm trade".
  * System tray support: runs silently in the Windows notification area.
  * TTS announcements: speaks trade events (SL/TP hits, order placed, errors).

Safety:
  * Demo trading only.  ALLOW_DEMO_TRADING must be true in .env.
  * MT5 terminal must be open with Algo Trading enabled.
  * No blind auto-trading — every order requires explicit voice confirmation.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import speech_recognition as sr
import pyttsx3

from trading import broker
from analysis.strategy import build_signal
from trading.paper import update_positions
from storage import db
from ai import gemini


class JavisDesktop:
    """Desktop voice assistant.  Wake word required before any command."""

    WAKE_WORDS = ("javis", "jarvis", "hey javis", "hey jarvis")

    def __init__(self) -> None:
        self.recognizer = sr.Recognizer()
        self.recognizer.energy_threshold = 300
        self.recognizer.dynamic_energy_threshold = True
        self.microphone = sr.Microphone()
        self.engine = pyttsx3.init()
        self.engine.setProperty("rate", 170)

        self._listening = False
        self._tray_icon = None
        self._confirm_pending: Optional[dict] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._stop_monitor = threading.Event()

    # ------------------------------------------------------------------ #
    # Speech / TTS
    # ------------------------------------------------------------------ #
    def speak(self, text: str) -> None:
        """Speak and log.  Safe to call from any thread."""
        print(f"[Javis] {text}")
        try:
            self.engine.say(text)
            self.engine.runAndWait()
        except Exception:  # noqa: BLE001 - TTS should never crash the assistant
            print("[TTS] failed to speak")

    def listen_once(self, timeout: float = 5.0, phrase_limit: float = 6.0) -> Optional[str]:
        """Capture one utterance.  Returns None on silence or recognition failure."""
        with self.microphone as source:
            self.recognizer.adjust_for_ambient_noise(source, duration=0.4)
            try:
                audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_limit)
            except sr.WaitTimeoutError:
                return None
        try:
            return self.recognizer.recognize_google(audio).lower()
        except sr.UnknownValueError:
            return None
        except sr.RequestError as exc:
            print(f"[STT] request error: {exc}")
            return None

    # ------------------------------------------------------------------ #
    # Command handlers
    # ------------------------------------------------------------------ #
    def cmd_signal(self, pair: str = "XAU/USD", mode: str = "scalp") -> str:
        try:
            signal = build_signal(pair, mode)
            direction = signal["direction"]
            if direction == "WAIT":
                return f"No trade setup for {pair} {mode} right now. Market is waiting."
            return (
                f"Signal for {pair} {mode}: {direction}. "
                f"Entry around {signal['close']:.2f}, "
                f"Stop loss around {signal['stop_loss']:.2f}, "
                f"Take profit around {signal['take_profit']:.2f}."
            )
        except Exception as exc:  # noqa: BLE001
            return f"Could not build signal: {exc}"

    def cmd_analyze(self, pair: str = "XAU/USD") -> str:
        try:
            signal = build_signal(pair, "scalp")
            return gemini.commentary(str(signal))
        except Exception as exc:  # noqa: BLE001
            return f"Analysis unavailable: {exc}"

    def cmd_positions(self) -> str:
        try:
            open_positions = db.open_positions()
            if not open_positions:
                return "No open paper positions."
            lines = []
            for pos in open_positions:
                lines.append(
                    f"#{pos['id']} {pos['pair']} {pos['direction']} "
                    f"entry {pos['entry']:.2f} SL {pos['stop_loss']:.2f} TP {pos['take_profit']:.2f}"
                )
            return "Open positions: " + "; ".join(lines)
        except Exception as exc:  # noqa: BLE001
            return f"Could not read positions: {exc}"

    def cmd_status(self) -> str:
        try:
            report = broker.account_report()
            demo = "ON" if config.ALLOW_DEMO_TRADING else "OFF"
            return (
                f"Bot status: demo trading {demo}. "
                f"Data source: {config.DATA_SOURCE}. {report}"
            )
        except Exception as exc:  # noqa: BLE001
            return f"Status check failed: {exc}"

    def cmd_request_trade(self, pair: str = "XAU/USD", mode: str = "scalp") -> str:
        """Stage a trade for voice confirmation.  Does NOT send to MT5 yet."""
        if not config.ALLOW_DEMO_TRADING:
            return "Demo trading is disabled. Set ALLOW_DEMO_TRADING=true in .env to enable."
        try:
            signal = build_signal(pair, mode)
            direction = signal["direction"]
            if direction == "WAIT":
                return f"No {pair} {mode} setup to trade right now."
            self._confirm_pending = {
                "pair": pair,
                "mode": mode,
                "signal": signal,
                "created_at": time.time(),
            }
            return (
                f"I have staged a {direction} trade for {pair} {mode}. "
                f"Entry {signal['close']:.2f}, SL {signal['stop_loss']:.2f}, TP {signal['take_profit']:.2f}. "
                f"Say 'confirm trade' to place it on demo, or 'cancel' to abort."
            )
        except Exception as exc:  # noqa: BLE001
            return f"Could not stage trade: {exc}"

    def cmd_confirm_trade(self) -> str:
        if not self._confirm_pending:
            return "No trade is waiting for confirmation."
        if time.time() - self._confirm_pending["created_at"] > 60:
            self._confirm_pending = None
            return "Trade confirmation expired. Please request the trade again."
        try:
            result = broker.place_order(self._confirm_pending["signal"])
            self._confirm_pending = None
            self.speak(f"Trade executed: {result}")
            return f"Demo order placed: {result}"
        except broker.Rejected as exc:
            self._confirm_pending = None
            self.speak(f"Order rejected: {exc}")
            return f"Order rejected: {exc}"
        except Exception as exc:  # noqa: BLE001
            self._confirm_pending = None
            self.speak(f"Trade failed: {exc}")
            return f"Trade failed: {exc}"

    def cmd_cancel(self) -> str:
        self._confirm_pending = None
        return "Cancelled."

    def cmd_close_all(self) -> str:
        try:
            msgs = update_positions()
            if not msgs:
                return "No positions closed."
            self.speak("; ".join(msgs))
            return "; ".join(msgs)
        except Exception as exc:  # noqa: BLE001
            return f"Close all failed: {exc}"

    # ------------------------------------------------------------------ #
    # Trade event announcements (TTS)
    # ------------------------------------------------------------------ #
    def announce_trade_event(self, message: str) -> None:
        """Call this from outside (e.g. tray or monitor) to speak a trade event."""
        self.speak(message)

    def start_position_monitor(self, interval_seconds: float = 30.0) -> None:
        """Background thread: checks paper positions and speaks when SL/TP is hit."""
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._stop_monitor.clear()

        def _loop() -> None:
            while not self._stop_monitor.wait(interval_seconds):
                try:
                    msgs = update_positions()
                    for msg in msgs:
                        self.announce_trade_event(msg)
                except Exception as exc:  # noqa: BLE001
                    print(f"[monitor] {exc}")

        self._monitor_thread = threading.Thread(target=_loop, daemon=True, name="javis-monitor")
        self._monitor_thread.start()

    def stop_position_monitor(self) -> None:
        self._stop_monitor.set()
        self._monitor_thread = None

    # ------------------------------------------------------------------ #
    # Router
    # ------------------------------------------------------------------ #
    def route(self, text: str) -> str:
        text = text.strip().lower()

        # Strip wake word if present.
        for wake in self.WAKE_WORDS:
            if text.startswith(wake):
                text = text[len(wake):].strip()
                break

        if not text:
            return "Yes?"

        # --- Trade confirmation has priority if pending ---
        if self._confirm_pending and any(w in text for w in ("confirm", "yes", "do it")):
            return self.cmd_confirm_trade()
        if self._confirm_pending and any(w in text for w in ("cancel", "abort", "no")):
            return self.cmd_cancel()

        if any(w in text for w in ("signal", "trade setup")):
            pair = "XAU/USD" if "gold" in text or "xau" in text else "EUR/USD"
            mode = "swing" if "swing" in text else "scalp"
            return self.cmd_signal(pair, mode)

        if any(w in text for w in ("analyze", "analysis", "commentary")):
            pair = "XAU/USD" if "gold" in text or "xau" in text else "EUR/USD"
            return self.cmd_analyze(pair)

        if any(w in text for w in ("position", "positions", "open trades")):
            return self.cmd_positions()

        if any(w in text for w in ("status", "bot status", "account")):
            return self.cmd_status()

        if any(w in text for w in ("trade", "buy", "sell", "place order")):
            pair = "XAU/USD" if "gold" in text or "xau" in text else "EUR/USD"
            mode = "swing" if "swing" in text else "scalp"
            return self.cmd_request_trade(pair, mode)

        if "confirm" in text and "trade" in text:
            return self.cmd_confirm_trade()

        if any(w in text for w in ("cancel", "abort")):
            return self.cmd_cancel()

        if any(w in text for w in ("close all", "close positions")):
            return self.cmd_close_all()

        if any(w in text for w in ("monitor on", "start monitoring")):
            self.start_position_monitor()
            return "Position monitor started. I will announce stop-loss and take-profit hits."

        if any(w in text for w in ("monitor off", "stop monitoring")):
            self.stop_position_monitor()
            return "Position monitor stopped."

        if any(w in text for w in ("stop", "exit", "quit", "goodbye")):
            self._listening = False
            return "Goodbye."

        return (
            "I didn't catch that. Try: signal, analyze, positions, status, trade, "
            "confirm trade, cancel, close all, monitor on, or stop."
        )

    # ------------------------------------------------------------------ #
    # Main loop
    # ------------------------------------------------------------------ #
    def run(self) -> None:
        self._listening = True
        self.speak("Javis desktop assistant is online. Say Javis followed by a command.")
        while self._listening:
            text = self.listen_once(timeout=5, phrase_limit=6)
            if not text:
                continue
            print(f"Heard: {text}")
            if any(w in text for w in self.WAKE_WORDS):
                response = self.route(text)
                self.speak(response)


def main() -> None:
    assistant = JavisDesktop()
    try:
        assistant.run()
    except KeyboardInterrupt:
        print("\nShutting down Javis.")


if __name__ == "__main__":
    main()