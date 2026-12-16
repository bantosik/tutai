"""Build a standalone Tutai.app bundle using py2app."""

from setuptools import setup

APP = ["src/tutai/__main__.py"]
DATA_FILES = []
OPTIONS = {
    "argv_emulation": False,
    "plist": {
        "CFBundleName": "Tutai",
        "CFBundleIdentifier": "com.tutai.app",
        "CFBundleVersion": "0.1.0",
        "LSUIElement": True,  # menu bar app — no dock icon
        "NSMicrophoneUsageDescription": "Tutai needs microphone access for speech-to-text.",
    },
    "packages": ["tutai", "faster_whisper", "llama_cpp", "piper", "rumps", "pynput"],
    "includes": ["sounddevice", "numpy", "onnxruntime", "yaml"],
}

setup(
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
