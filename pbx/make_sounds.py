"""Turns the texts in telephony.yaml into announcements that Asterisk can play.

Usage: make_sounds.py telephony.yaml OUTPUT_FOLDER. Needs RHVoice, sox and PyYAML.
"""

import subprocess
import sys
from pathlib import Path

import yaml

# A Ukrainian voice under CC BY-ND 4.0, which allows business use.
VOICE = "Marianna"


def main() -> None:
    source, folder = Path(sys.argv[1]), Path(sys.argv[2])
    texts = yaml.safe_load(source.read_text(encoding="utf-8"))["texts"]
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        spoken = folder / f"{name}.speech.wav"
        speak = ["RHVoice-test", "-p", VOICE, "-o", str(spoken)]
        subprocess.run(speak, input=text.encode(), check=True)
        # Telephone quality: 8 kHz, one channel, 16 bits, with half a second of silence after.
        phone = ["-r", "8000", "-c", "1", "-b", "16", "-e", "signed-integer"]
        final = folder / f"{name}.wav"
        effects = ["gain", "-n", "-3", "pad", "0.2", "0.5"]
        subprocess.run(["sox", str(spoken), *phone, str(final), *effects], check=True)
        spoken.unlink()
        if final.stat().st_size < 8000:
            raise SystemExit(f"{name}: the announcement came out empty")


if __name__ == "__main__":
    main()
