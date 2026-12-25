"""
System tray icon for Javis Desktop Voice Assistant.

Runs the assistant in a background thread and sits in the Windows
notification area.  Right-click the tray icon for quick actions:
  * Start / Stop listening
  * Show / Hide console window
  * Exit

Requires: pystray, Pillow
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from typing import Optional

import pystray
from PIL import Image, ImageDraw
from voice.desktop_assistant import JavisDesktop


def _create_icon_image() -> Image.Image:
    """Draw a simple tray icon (a gold circle with a 'J')."""
    size = 64
    image = Image.new("RGB", (size, size), (20, 20, 20))
    draw = ImageDraw.Draw(image)
    draw.ellipse([8, 8, size - 8, size - 8], fill=(212, 175, 55))  # gold
    draw.text((22, 16), "J", fill=(20, 20, 20))
    return image


class JavisTray:
    def __init__(self) -> None:
        self.assistant = JavisDesktop()
        self._assistant_thread: Optional[threading.Thread] = None
        self._icon: Optional[pystray.Icon] = None
        self._running = False

    # ------------------------------------------------------------------ #
    # Assistant control
    # ------------------------------------------------------------------ #
    def _start_assistant(self) -> None:
        if self._assistant_thread and self._assistant_thread.is_alive():
            return
        self._running = True
        self._assistant_thread = threading.Thread(
            target=self.assistant.run, daemon=True, name="javis-assistant"
        )
        self._assistant_thread.start()

    def _stop_assistant(self) -> None:
        self.assistant._listening = False
        self.assistant.stop_position_monitor()
        self._running = False

    # ------------------------------------------------------------------ #
    # Tray menu actions
    # ------------------------------------------------------------------ #
    def _on_start(self, _icon, _item) -> None:
        self._start_assistant()
        self.assistant.speak("Javis is now listening.")

    def _on_stop(self, _icon, _item) -> None:
        self._stop_assistant()
        self.assistant.speak("Javis has stopped listening.")

    def _on_monitor_on(self, _icon, _item) -> None:
        self.assistant.start_position_monitor()
        self.assistant.speak("Position monitor started.")

    def _on_monitor_off(self, _icon, _item) -> None:
        self.assistant.stop_position_monitor()
        self.assistant.speak("Position monitor stopped.")

    def _on_exit(self, _icon, _item) -> None:
        self._stop_assistant()
        if self._icon:
            self._icon.stop()

    # ------------------------------------------------------------------ #
    # Run
    # ------------------------------------------------------------------ #
    def run(self) -> None:
        self._icon = pystray.Icon(
            "javis",
            _create_icon_image(),
            "Javis Desktop Assistant",
            menu=pystray.Menu(
                pystray.MenuItem("Start Listening", self._on_start),
                pystray.MenuItem("Stop Listening", self._on_stop),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Monitor On", self._on_monitor_on),
                pystray.MenuItem("Monitor Off", self._on_monitor_off),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit", self._on_exit),
            ),
        )
        self._start_assistant()
        self._icon.run()


def main() -> None:
    tray = JavisTray()
    try:
        tray.run()
    except KeyboardInterrupt:
        print("\nShutting down Javis tray.")


if __name__ == "__main__":
    main()