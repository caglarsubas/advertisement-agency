"""Synthesize a scratch voice in an isolated eSpeak NG process."""

import ctypes as c
import sys
import wave
from pathlib import Path


def speak(text: str, language: str, output: Path) -> None:
    from espeakng_loader import get_data_path, get_library_path

    lib = c.CDLL(get_library_path())
    data_dir = str(Path(get_data_path()).parent).encode()
    rate = lib.espeak_Initialize(2, 0, data_dir, 0)  # synchronous retrieval
    if rate <= 0 or lib.espeak_SetVoiceByName(language.encode()) != 0:
        raise RuntimeError(f"eSpeak NG voice unavailable for {language}")
    with wave.open(str(output), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        callback_type = c.CFUNCTYPE(c.c_int, c.POINTER(c.c_short), c.c_int, c.c_void_p)

        @callback_type
        def receive(samples, count, events):
            if samples and count:
                wav.writeframesraw(c.string_at(samples, count * 2))
            return 0

        lib.espeak_SetSynthCallback(receive)
        data = text.encode("utf-8") + b"\0"
        status = lib.espeak_Synth(data, c.c_size_t(len(data)), 0, 1, 0, 1, None, None)
        if status:
            raise RuntimeError(f"eSpeak NG synthesis failed ({status})")
    lib.espeak_Terminate()


if __name__ == "__main__":
    speak(sys.stdin.read(), sys.argv[1], Path(sys.argv[2]))
