"""macOS menu bar app: always-on wake-word voice dispatch."""

from __future__ import annotations

import dataclasses
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser

import numpy as np
import objc
import rumps
from AppKit import NSImage, NSObject  # pyright: ignore[reportAttributeAccessIssue]
from PyObjCTools import AppHelper

from localai import client
from localai.client import get_server_url
from localai.config import AppConfig
from localai.datalog import make_logger
from localai.pipeline import Pipeline, _play_sound_async
from localai.registers import RING_SIZE, preview
from localai.selection import ax_trusted, prompt_ax_trust, snapshot_factory
from localai.wake_listener import (
    S_ARMED,
    S_LISTENING,
    S_PAUSED,
    S_STOPPED,
    TriggerMatch,
    WakeListener,
)

logger = logging.getLogger(__name__)


class _ClickTarget(NSObject):
    """NSObject that routes status-item clicks to a Python callable.

    rumps doesn't expose the raw NSStatusItem button, so when we want a click
    to do something other than open the menu (e.g. cancel) we need to set
    `target`/`action` on the NSStatusItem's button — and the target must be
    a real ObjC object.
    """

    def initWithCallback_(self, callback):
        self = objc.super(_ClickTarget, self).init()  # pyright: ignore[reportAttributeAccessIssue]
        if self is None:
            return None
        self._callback = callback
        return self

    def click_(self, _sender) -> None:
        try:
            self._callback()
        except Exception:
            logger.exception("Status-item click handler failed")


def _sf_symbol(name: str) -> NSImage | None:
    """Build a template NSImage from an SF Symbol name (macOS 11+)."""
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, "LocalAI")
    if img is not None:
        img.setTemplate_(True)
    return img


# Per-state SF Symbol mapping — template images are smaller than text and
# slightly less likely to be hidden behind the notch on crowded menu bars.
# `listening_busy` is used when LISTENING with in-flight workers.
_STATE_ICONS = {
    "listening": "waveform",
    "listening_busy": "waveform.circle",
    "armed": "mic.fill",
    "paused": "pause.circle",
    "stopped": "circle.slash",
}


class LocalAIApp(rumps.App):
    def __init__(self, config: AppConfig) -> None:
        # title="" — we render an SF Symbol icon in _setup; rumps.App
        # falls back to the name if both title and image are empty so we
        # need to keep title cleared explicitly when we swap states.
        super().__init__("LocalAI", title="", quit_button=None)
        self.config = config
        # Single shared data logger — captures voice-pipeline events for
        # later model training. NullLogger when data_logging.enabled=false
        # (so call sites don't need to branch).
        self._datalog = make_logger(config.data_logging)
        self.pipeline = Pipeline(config, data_logger=self._datalog)

        self._status_item = rumps.MenuItem("Status: starting…")
        self._pause_item = rumps.MenuItem("Pause Listening", callback=self._toggle_pause)
        self._cancel_item = rumps.MenuItem("Cancel Command", callback=self._on_cancel_menu)
        # Disabled until ARMED/PROCESSING — set_callback(None) auto-greys it.
        self._cancel_item.set_callback(None)
        self._annotate_item = rumps.MenuItem(
            "Open Annotator", callback=self._open_annotator
        )
        self._registers_page_item = rumps.MenuItem(
            "Open Registers", callback=self._open_registers_page
        )
        self._inbox_item = rumps.MenuItem(
            "Open Inbox", callback=self._open_inbox
        )
        # Health row: the answer to "what failed last night" without
        # opening anything. Never takes a callback — it is a readout, and
        # a clickable row that does nothing is worse than a plain one.
        # Reports the voice-memo pipeline because that is where work
        # starts and no LocalAI surface used to show it at all.
        self._health_item = rumps.MenuItem("Memos: …")
        self._health_item.set_callback(None)
        # Selection-input skills need Accessibility. The System Settings
        # picker can't add a hidden-.venv symlinked python, so the app
        # registers itself via the AX prompt instead (selection.py).
        self._ax_item = rumps.MenuItem(
            "Enable Selection Access…", callback=self._prompt_ax
        )

        # Register HUD — one row per ring register (docs/registers.md).
        # Rows show a preview of the register's content; clicking a
        # non-empty row copies it to the clipboard (mouse equivalent of
        # "skopiuj rejestr N"). Titles refresh via the register file's
        # on_change callback.
        self._registers_menu = rumps.MenuItem("Registers")
        self._register_items: list[rumps.MenuItem] = []
        self._register_callbacks = [self._make_register_copy(i) for i in range(RING_SIZE)]
        for i in range(RING_SIZE):
            item = rumps.MenuItem(f"r{i} —")
            item.set_callback(None)
            self._registers_menu.add(item)
            self._register_items.append(item)

        self.menu = [
            self._status_item,
            self._health_item,
            None,
            self._pause_item,
            self._cancel_item,
            self._registers_menu,
            self._registers_page_item,
            self._inbox_item,
            self._annotate_item,
            self._ax_item,
            None,
            rumps.MenuItem("Quit", callback=self._quit),
        ]
        self.pipeline.registers.on_change = self._on_registers_change

        self._wake_listener: WakeListener | None = None
        self._button_down_at = 0.0
        self._buttons = None  # buttons.ButtonListener, kept alive for its tap
        self._click_target: _ClickTarget | None = None

        # Per-utterance menu rows. Each in-flight utterance gets an
        # NSMenuItem inserted just below the status row, updated in-place
        # as it moves through Queued → Transcribing → Classifying →
        # Dispatching. uid comes from WakeListener so it joins the
        # data-log events for the same command.
        self._utterance_items: dict[int, rumps.MenuItem] = {}

    def run(self, **kwargs) -> None:
        # Defer setup until the run loop is up so AppKit calls land on main.
        self._setup_timer = rumps.Timer(self._setup, 0.1)
        self._setup_timer.start()
        super().run(**kwargs)

    # ── setup ────────────────────────────────────────────────────────────

    def _setup(self, timer: rumps.Timer) -> None:
        timer.stop()
        self._click_target = _ClickTarget.alloc().initWithCallback_(self._on_icon_cancel)
        # Install the initial menu-bar icon now that _nsapp exists.
        self._set_icon("listening")
        # Registers persisted from a previous session — render them now.
        self._refresh_registers()
        threading.Thread(target=self._bootstrap, daemon=True).start()
        # Status poll. 30s: the numbers it shows move on a 15-minute
        # pipeline timer and at human triage speed, so anything faster
        # would spend launchctl calls to redraw the same row.
        self._status_timer = rumps.Timer(self._poll_status, 30.0)
        self._status_timer.start()
        self._poll_status(None)

    # ── status poll ──────────────────────────────────────────────────────

    def _poll_status(self, _timer: rumps.Timer | None) -> None:
        """Kick off a status fetch. rumps.Timer fires on the main thread,
        so the HTTP call itself goes to a worker — a slow or dead server
        must not freeze the menu bar."""
        url = get_server_url()
        if not url:
            return
        threading.Thread(target=self._fetch_status, args=(url,), daemon=True).start()

    def _fetch_status(self, url: str) -> None:
        try:
            data = client.status(url)
        except Exception as exc:
            # Server down is a normal transient (it restarts on deploy),
            # so this is a readout, not an error worth a traceback.
            AppHelper.callAfter(self._apply_status, None, str(exc))
            return
        AppHelper.callAfter(self._apply_status, data, None)

    def _apply_status(self, data: dict | None, error: str | None) -> None:
        """Runs on the main thread. Badges the Inbox row with the count of
        decisions waiting, and renders pipeline health on its own row.

        The badge counts `triage` only — never unread. Unread is "have I
        looked at this"; triage is "is something waiting on me". Merging
        the two is exactly the conflation the inbox lanes removed, and a
        menu bar that reads 41 when nothing is owed is how a person learns
        to ignore a number.
        """
        if error is not None or not data:
            self._health_item.title = "Memos: server unreachable"
            self._inbox_item.title = "Open Inbox"
            return
        lanes = (data.get("inbox") or {}).get("lanes") or {}
        triage = int(lanes.get("triage") or 0)
        self._inbox_item.title = f"Open Inbox ({triage})" if triage else "Open Inbox"

        p = data.get("pipeline") or {}
        if not p.get("installed"):
            self._health_item.title = "Memos: pipeline not installed"
            return
        dead = len(p.get("dead_letter") or [])
        bits = [f"{p.get('runs', '?')} passes"]
        if p.get("last_exit") not in (None, 0):
            bits.append(f"last exit {p['last_exit']}")
        if dead:
            bits.append(f"{dead} dead-letter")
        mark = "⚠ " if (dead or p.get("last_exit") not in (None, 0)) else ""
        self._health_item.title = f"{mark}Memos: " + " · ".join(bits)

    def _set_icon(self, state: str) -> None:
        """Swap the status-item image to the SF Symbol matching `state`.

        rumps' icon setter routes through `setStatusBarIcon` + a
        `fallbackOnName` step that re-adds the app name as text whenever the
        title is empty AND the image hasn't been pushed yet, leaving us
        with a stale "LocalAI" string. We bypass that here by setting the
        image directly on NSStatusItem and then explicitly clearing the
        title — guarantees icon-only rendering.
        """
        symbol = _STATE_ICONS.get(state, "waveform")
        img = _sf_symbol(symbol)
        try:
            nsstatusitem = self._nsapp.nsstatusitem
        except AttributeError:
            return
        if img is None:
            print(f"[icon] symbol={symbol!r} unavailable; falling back to text",
                  file=sys.stderr, flush=True)
            nsstatusitem.setImage_(None)
            nsstatusitem.setTitle_("AI")
            return
        self._icon_nsimage = img
        nsstatusitem.setImage_(img)
        nsstatusitem.setTitle_("")
        print(
            f"[icon] state={state} symbol={symbol} size={tuple(img.size())}",
            file=sys.stderr, flush=True,
        )

    def _bootstrap(self) -> None:
        self.pipeline.load_models(self._update_status)
        if not self.pipeline.is_ready:
            return
        self._wake_listener = WakeListener(
            audio_config=self.config.audio,
            wake_word=self.config.wake.word,
            wake_threshold=self.config.wake.threshold,
            command_silence_s=self.config.wake.silence_duration,
            max_command_s=self.config.wake.max_command_duration,
            on_state_change=self._on_state_change,
            on_command_audio=self._on_command_audio,
            on_mic_error=self._on_mic_error,
            data_logger=self._datalog,
            # Trigger detection — runs prefix-STT against the same backend
            # that does the final pass and matches the result against the
            # trigger registry in pipeline.py. None on either disables the
            # mid-flight profile switch and behaves like the pre-refactor
            # listener.
            prefix_stt=self.pipeline.prefix_stt,
            match_trigger=self.pipeline.match_trigger,
            # Freeze clipboard/selection at wake-fire so copying the next
            # snippet during STT/classify can't contaminate the command
            # that's still in flight (selection.py has the full analysis).
            snapshot_factory=snapshot_factory(
                self.pipeline.wants_selection_snapshot,
                self.pipeline.wants_frontmost_snapshot,
            ),
        )
        self._wake_listener.start()
        # Event taps belong to a run loop; the main one is the app's.
        AppHelper.callAfter(self._install_buttons)

    def _install_buttons(self) -> None:
        """Mouse buttons / F-keys that start a capture without the wake
        word (buttons.py). A bad binding in config is logged and leaves
        the buttons off — it must not take the wake word down with it."""
        cfg = self.config.buttons
        if not cfg.enabled:
            return
        from localai.buttons import (
            ACTION_COMMAND,
            ACTION_DICTATION,
            ButtonListener,
            ButtonMap,
            parse_binding,
        )
        try:
            button_map = ButtonMap({
                ACTION_DICTATION: parse_binding(cfg.dictation),
                ACTION_COMMAND: parse_binding(cfg.command),
            })
        except ValueError as e:
            print(f"[buttons] disabled: {e}", file=sys.stderr, flush=True)
            return
        self._buttons = ButtonListener(
            button_map, self._on_button, swallow=cfg.swallow,
            on_release=self._on_button_release,
        )
        self._buttons.install()

    def _on_button(self, action: str) -> None:
        """Event-tap callback (main thread) — hand off, never block."""
        if self._wake_listener is None:
            return
        self._button_down_at = time.monotonic()
        self._wake_listener.set_button_held(True)
        match = None
        if action == "dictation":
            match = self.pipeline.skill_match(
                self.config.buttons.dictation_skill,
                paste=self.config.buttons.dictation_paste,
            )
            silence = self.config.buttons.dictation_silence_s
            if match is not None and silence > 0:
                match = dataclasses.replace(
                    match,
                    profile=dataclasses.replace(match.profile, silence_s=silence),
                )
            if match is None:
                print(
                    f"[buttons] skill {self.config.buttons.dictation_skill!r} "
                    "not loaded — capturing as a plain command",
                    file=sys.stderr, flush=True,
                )
        if not self._wake_listener.request_capture(match):
            print("[buttons] ignored: listener stopped", file=sys.stderr, flush=True)

    def _on_mic_error(self) -> None:
        """A button pressed while paused could not open the microphone."""
        from localai.cli_dispatch import _notify
        _play_sound_async(self.config.feedback.sound_error)
        _notify("LocalAI", "Could not open the microphone. Check Sound → Input.")

    def _on_button_release(self) -> None:
        """Push-to-talk: letting go of a held button ends its capture. After
        a tap (under HOLD_S) the capture keeps running, and silence or a
        second press ends it."""
        from localai.buttons import HOLD_S
        if self._wake_listener is None:
            return
        self._wake_listener.set_button_held(False)
        if time.monotonic() - self._button_down_at >= HOLD_S:
            self._wake_listener.finish_capture()

    # ── state / UI ───────────────────────────────────────────────────────

    def _on_state_change(self, state: str, inflight: int = 0) -> None:
        # WakeListener fires this from its audio thread or worker thread;
        # bounce to main before touching AppKit.
        AppHelper.callAfter(self._apply_state, state, inflight)

    def _apply_state(self, state: str, inflight: int) -> None:
        if state == S_LISTENING:
            label = (
                f"Status: listening · {inflight} processing"
                if inflight > 0
                else "Status: listening"
            )
            icon_state = "listening_busy" if inflight > 0 else "listening"
        elif state == S_ARMED:
            label = "Status: armed — speak"
            icon_state = "armed"
            # Capture-start cue: wake fired and we're now recording. Plays
            # exactly once per ARMED transition (state changes only fire
            # on actual transitions, so re-entering the same state is a
            # no-op). Independent of the capture-end and dispatch-done
            # cues handled elsewhere.
            _play_sound_async(self.config.feedback.sound_capture_start)
        elif state == S_PAUSED:
            label = "Status: paused"
            icon_state = "paused"
        elif state == S_STOPPED:
            label = "Status: stopped"
            icon_state = "stopped"
        else:
            label = f"Status: {state}"
            icon_state = "listening"

        self._status_item.title = label
        self._set_icon(icon_state)

        # Cancel only meaningful while ARMED — once a worker is dispatched,
        # the STT/LLM call is in flight and not cleanly cancellable.
        if state == S_ARMED:
            self._cancel_item.set_callback(self._on_cancel_menu)
        else:
            self._cancel_item.set_callback(None)

        self._pause_item.title = "Resume Listening" if state == S_PAUSED else "Pause Listening"

        self._apply_click_intercept(state)

    def _apply_click_intercept(self, state: str) -> None:
        """When ARMED, single click on the menu-bar icon cancels the capture
        and the menu is suppressed. Otherwise the menu pops normally."""
        nsstatusitem = self._nsapp.nsstatusitem
        button = nsstatusitem.button()
        if state == S_ARMED:
            nsstatusitem.setMenu_(None)
            button.setTarget_(self._click_target)
            button.setAction_("click:")
        else:
            mainmenu = self._nsapp._app["_menu"]
            nsstatusitem.setMenu_(mainmenu._menu)
            button.setTarget_(None)
            button.setAction_(None)

    def _update_status(self, status: str) -> None:
        # Used during model-loading bootstrap (no utterance yet). Once the
        # listener takes over, per-utterance status flows through the
        # _utterance_status path below.
        AppHelper.callAfter(self._set_status_label, status)

    def _set_status_label(self, status: str) -> None:
        self._status_item.title = f"Status: {status}"

    # ── per-utterance UI ─────────────────────────────────────────────────

    def _add_utterance_item(self, uid: int, label: str) -> None:
        """Insert a new menu row for an in-flight utterance, right after the
        status row. Runs on main thread."""
        item = rumps.MenuItem(f"#{uid + 1} {label}")
        try:
            nsmenu = self._nsapp._app["_menu"]._menu
            # Status item lives at index 0; insert each new utterance row
            # directly below it. Older in-flight rows shift down.
            nsmenu.insertItem_atIndex_(item._menuitem, 1)
        except Exception:
            logger.exception("Failed to insert utterance menu item")
            return
        self._utterance_items[uid] = item

    def _update_utterance_item(self, uid: int, label: str) -> None:
        """Update the label of an existing utterance row. Runs on main thread."""
        item = self._utterance_items.get(uid)
        if item is None:
            return
        item.title = f"#{uid + 1} {label}"

    def _remove_utterance_item(self, uid: int) -> None:
        """Remove an utterance row. Runs on main thread."""
        item = self._utterance_items.pop(uid, None)
        if item is None:
            return
        try:
            nsmenu = self._nsapp._app["_menu"]._menu
            nsmenu.removeItem_(item._menuitem)
        except Exception:
            logger.exception("Failed to remove utterance menu item")

    # ── register HUD ─────────────────────────────────────────────────────

    def _make_register_copy(self, idx: int):
        """Click handler factory: copy register `idx` to the clipboard."""

        def _copy(_sender: rumps.MenuItem) -> None:
            value = self.pipeline.registers.snapshot()[idx]
            if value.strip():
                subprocess.run(["pbcopy"], input=value, text=True, check=False)

        return _copy

    def _on_registers_change(self) -> None:
        # Fires from the pipeline worker thread after every register
        # mutation; bounce to main before touching AppKit.
        AppHelper.callAfter(self._refresh_registers)

    def _refresh_registers(self) -> None:
        snap = self.pipeline.registers.snapshot()
        for i, (item, value) in enumerate(zip(self._register_items, snap)):
            if value.strip():
                item.title = f"r{i}  {preview(value)}"
                item.set_callback(self._register_callbacks[i])
            else:
                item.title = f"r{i} —"
                item.set_callback(None)  # greyed out

    # ── callbacks ────────────────────────────────────────────────────────

    def _on_command_audio(
        self,
        audio: np.ndarray,
        uid: int,
        match: TriggerMatch | None,
        snapshot: dict | None = None,
    ) -> None:
        """Runs on the WakeListener worker thread. `uid` is minted by the
        listener and shared with the data log, so menu rows and
        events.jsonl entries use matching ids. `match` carries the trigger-
        registry hit detected during prefix-STT (None if no trigger).
        Surfaces a per-utterance menu row, runs the pipeline with a status
        callback that updates *that* row, and removes the row when done."""
        # Capture-end cue: the wake listener has finalized audio capture
        # and handed us the buffer. Plays before pipeline kickoff so the
        # user hears "got it" the moment the mic stops, not after STT
        # completes.
        _play_sound_async(self.config.feedback.sound_capture_end)
        initial_label = (
            f"Queued ({match.payload.get('kind')})"
            if match is not None and isinstance(match.payload, dict)
            else "Queued"
        )
        AppHelper.callAfter(self._add_utterance_item, uid, initial_label)

        def on_status(status: str) -> None:
            AppHelper.callAfter(self._update_utterance_item, uid, status)

        try:
            self.pipeline.process_command(
                audio, on_status, uid=uid, match=match, snapshot=snapshot
            )
        finally:
            AppHelper.callAfter(self._remove_utterance_item, uid)

    def _toggle_pause(self, _sender: rumps.MenuItem) -> None:
        if self._wake_listener is None:
            return
        if self._wake_listener.is_paused:
            if not self._wake_listener.resume():
                # The listener stayed PAUSED — say so instead of silently
                # leaving a menu that claims "Resume Listening" forever.
                from localai.cli_dispatch import _notify
                _notify(
                    "LocalAI",
                    "Could not reopen the microphone. Check Sound → Input "
                    "(a Bluetooth headset may have dropped its mic profile), "
                    "then try Resume Listening again.",
                )
        else:
            self._wake_listener.pause()

    def _on_cancel_menu(self, _sender: rumps.MenuItem) -> None:
        if self._wake_listener is not None:
            self._wake_listener.cancel()

    def _open_annotator(self, _sender: rumps.MenuItem) -> None:
        """Open the localai-server annotation UI in the user's default browser.
        Uses LOCALAI_SERVER if set (talking to whichever server the menu app
        is actually using), else the standard 127.0.0.1:8765 default."""
        base = os.environ.get("LOCALAI_SERVER", "http://127.0.0.1:8765").rstrip("/")
        try:
            webbrowser.open(f"{base}/annotate")
        except Exception:
            logger.exception("failed to open annotator URL")

    def _prompt_ax(self, _sender: rumps.MenuItem) -> None:
        """Register this process in the Accessibility list via the system
        prompt. Already trusted → confirm; not yet → the dialog appears,
        the user flips the toggle, then restarts the menu app."""
        from localai.cli_dispatch import _notify
        if ax_trusted():
            _notify("LocalAI", "Selection access already granted ✓")
            return
        prompt_ax_trust()
        _notify(
            "LocalAI",
            "Włącz przełącznik przy localai-python w Accessibility, "
            "potem zrestartuj LocalAI (kickstart).",
        )

    def _open_inbox(self, _sender: rumps.MenuItem) -> None:
        """Open the server's /inbox — queued results of background skills
        (flashcards, explanations, fact-checks) for later review."""
        base = os.environ.get("LOCALAI_SERVER", "http://127.0.0.1:8765").rstrip("/")
        try:
            webbrowser.open(f"{base}/inbox")
        except Exception:
            logger.exception("failed to open inbox URL")

    def _open_registers_page(self, _sender: rumps.MenuItem) -> None:
        """Open the server's /registers web console — same RegisterFile
        this app mutates by voice, plus a typed opcode console."""
        base = os.environ.get("LOCALAI_SERVER", "http://127.0.0.1:8765").rstrip("/")
        try:
            webbrowser.open(f"{base}/registers")
        except Exception:
            logger.exception("failed to open registers URL")

    def _on_icon_cancel(self) -> None:
        if self._wake_listener is not None:
            self._wake_listener.cancel()

    def _quit(self, _sender: rumps.MenuItem) -> None:
        if self._wake_listener is not None:
            self._wake_listener.stop()
        rumps.quit_application()
