"""Build a standalone LocalAI.app bundle using py2app."""

from setuptools import setup

APP = ["src/localai/__main__.py"]
DATA_FILES = []
OPTIONS = {
    "argv_emulation": False,
    "plist": {
        "CFBundleName": "LocalAI",
        "CFBundleIdentifier": "com.localai.app",
        "CFBundleVersion": "0.1.0",
        "LSUIElement": True,  # menu bar app — no dock icon
        "NSMicrophoneUsageDescription": "LocalAI needs microphone access for speech-to-text.",
    },
    "packages": ["localai", "faster_whisper", "llama_cpp", "piper", "rumps", "pynput"],
    "includes": ["sounddevice", "numpy", "onnxruntime", "yaml"],
}

setup(
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
