"""macOS permission checks for accessibility and microphone."""

from __future__ import annotations

import subprocess


def check_accessibility() -> bool:
    """Check if the current process has accessibility permissions."""
    try:
        from ApplicationServices import AXIsProcessTrusted  # pyright: ignore[reportAttributeAccessIssue]

        return AXIsProcessTrusted()
    except ImportError:
        # If pyobjc not installed yet, assume not trusted
        return False


def request_accessibility() -> None:
    """Open System Settings to the Accessibility privacy pane."""
    subprocess.run(
        ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"],
        check=False,
    )


def check_microphone() -> bool:
    """Attempt a short recording to verify microphone access."""
    try:
        import sounddevice as sd

        sd.rec(160, samplerate=16000, channels=1, dtype="float32", blocking=True)
        return True
    except Exception:
        return False
