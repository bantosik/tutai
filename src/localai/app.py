"""macOS menu bar application using rumps."""

from __future__ import annotations

import logging
import threading

import rumps

from localai.config import AppConfig
from localai.hotkeys import HotkeyManager
from localai.pipeline import Pipeline

logger = logging.getLogger(__name__)


class LocalAIApp(rumps.App):
    """Menu bar application for LocalAI."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__("LocalAI", title="AI", quit_button=None)
        self.config = config
        self.pipeline = Pipeline(config)
        self.hotkey_manager = HotkeyManager(config.hotkeys)

        # Menu items
        self._status_item = rumps.MenuItem("Status: Loading...")
        self._mode_item = rumps.MenuItem(
            f"Mode: {'server' if self.pipeline.server_url else 'local'}"
        )
        self._dictation_item = rumps.MenuItem(
            f"Dictation [{config.hotkeys.dictation}]",
            callback=self._manual_dictation,
        )
        self._assistant_item = rumps.MenuItem(
            f"Assistant [{config.hotkeys.assistant}]",
            callback=self._manual_assistant,
        )
        self._dispatch_item = rumps.MenuItem(
            f"Dispatch [{config.hotkeys.dispatch}]",
            callback=self._manual_dispatch,
        )

        self.menu = [
            self._status_item,
            self._mode_item,
            None,
            self._dictation_item,
            self._assistant_item,
            self._dispatch_item,
            None,
            rumps.MenuItem("Quit", callback=self._quit),
        ]

    def run(self, **kwargs) -> None:
        """Start the app with setup callback."""
        # Use a timer to kick off setup after the run loop starts
        self._setup_timer = rumps.Timer(self._setup, 0.1)
        self._setup_timer.start()
        super().run(**kwargs)

    def _setup(self, _timer: rumps.Timer) -> None:
        """Initialize models and hotkeys after the run loop starts."""
        _timer.stop()

        # Load models in background
        thread = threading.Thread(
            target=self.pipeline.load_models,
            args=(self._update_status,),
            daemon=True,
        )
        thread.start()

        # Wire up hotkeys
        self.hotkey_manager.on_dictation_start = self._on_dictation_start
        self.hotkey_manager.on_dictation_stop = self._on_dictation_stop
        self.hotkey_manager.on_assistant_start = self._on_assistant_start
        self.hotkey_manager.on_assistant_stop = self._on_assistant_stop
        self.hotkey_manager.on_dispatch_start = self._on_dispatch_start
        self.hotkey_manager.on_dispatch_stop = self._on_dispatch_stop
        self.hotkey_manager.start()

    def _update_status(self, status: str) -> None:
        """Update the status menu item (thread-safe via rumps)."""
        self._status_item.title = f"Status: {status}"
        # Brief title indicator
        if "Recording" in status:
            self.title = "AI [REC]"
        elif (
            "Transcribing" in status
            or "Thinking" in status
            or "Classifying" in status
            or "Dispatching" in status
        ):
            self.title = "AI ..."
        elif "Error" in status:
            self.title = "AI [!]"
        else:
            self.title = "AI"

    def _on_dictation_start(self) -> None:
        if not self.pipeline.is_ready:
            return
        self._update_status("Recording (dictation)...")
        self.pipeline.start_recording()

    def _on_dictation_stop(self) -> None:
        if not self.pipeline.is_ready:
            return
        threading.Thread(
            target=self.pipeline.run_dictation,
            args=(self._update_status,),
            daemon=True,
        ).start()

    def _on_assistant_start(self) -> None:
        if not self.pipeline.is_ready:
            return
        self._update_status("Recording (assistant)...")
        self.pipeline.start_recording()

    def _on_assistant_stop(self) -> None:
        if not self.pipeline.is_ready:
            return
        threading.Thread(
            target=self.pipeline.run_assistant,
            args=(self._update_status,),
            daemon=True,
        ).start()

    def _on_dispatch_start(self) -> None:
        if not self.pipeline.is_ready:
            return
        self._update_status("Recording (dispatch)...")
        self.pipeline.start_recording()

    def _on_dispatch_stop(self) -> None:
        if not self.pipeline.is_ready:
            return
        threading.Thread(
            target=self.pipeline.run_dispatch,
            args=(self._update_status,),
            daemon=True,
        ).start()

    def _manual_dictation(self, _sender: rumps.MenuItem) -> None:
        """Manual trigger: start recording, stop after VAD silence."""
        if not self.pipeline.is_ready:
            rumps.notification("LocalAI", "", "Models still loading...")
            return

        def _run():
            self._update_status("Recording (dictation)...")
            self.pipeline.start_recording()
            self.pipeline.recorder.wait_for_stop()
            self.pipeline.run_dictation(self._update_status)

        threading.Thread(target=_run, daemon=True).start()

    def _manual_assistant(self, _sender: rumps.MenuItem) -> None:
        """Manual trigger: start recording, stop after VAD silence."""
        if not self.pipeline.is_ready:
            rumps.notification("LocalAI", "", "Models still loading...")
            return

        def _run():
            self._update_status("Recording (assistant)...")
            self.pipeline.start_recording()
            self.pipeline.recorder.wait_for_stop()
            self.pipeline.run_assistant(self._update_status)

        threading.Thread(target=_run, daemon=True).start()

    def _manual_dispatch(self, _sender: rumps.MenuItem) -> None:
        """Manual trigger: start recording, stop after VAD silence, dispatch."""
        if not self.pipeline.is_ready:
            rumps.notification("LocalAI", "", "Models still loading...")
            return

        def _run():
            self._update_status("Recording (dispatch)...")
            self.pipeline.start_recording()
            self.pipeline.recorder.wait_for_stop()
            self.pipeline.run_dispatch(self._update_status)

        threading.Thread(target=_run, daemon=True).start()

    def _quit(self, _sender: rumps.MenuItem) -> None:
        self.hotkey_manager.stop()
        rumps.quit_application()
