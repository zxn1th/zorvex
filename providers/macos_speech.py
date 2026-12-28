"""AVSpeechSynthesizer worker. Its main run loop delivers PCM without a sound device."""

import json
import struct
import sys
import threading
import time


def main():
    from AVFoundation import AVSpeechSynthesizer, AVSpeechUtterance, AVSpeechSynthesisVoice
    from Foundation import NSDate, NSRunLoop
    from objc import autorelease_pool

    synthesizer = AVSpeechSynthesizer.alloc().init()
    runloop = NSRunLoop.currentRunLoop()
    output = sys.stdout.buffer
    for line in sys.stdin.buffer:
        with autorelease_pool():
            request = json.loads(line)
            utterance = AVSpeechUtterance.speechUtteranceWithString_(request["text"])
            if request["voice"]:
                voice = next((v for v in AVSpeechSynthesisVoice.speechVoices()
                              if v.name() == request["voice"]), None)
                if voice is None:
                    raise ValueError("The selected voice is unavailable")
                utterance.setVoice_(voice)
            if request["rate"]:
                utterance.setRate_(max(.16, min(.85, .5 + request["rate"] * .035)))
            finished = threading.Event()
            errors = []

            def receive(buffer):
                try:
                    frames = buffer.frameLength()
                    if frames <= 1:
                        finished.set()
                        return
                    fmt = buffer.format()
                    if fmt.commonFormat() != 1 or fmt.channelCount() != 1:
                        raise ValueError("Unsupported native speech buffer format")
                    data = buffer.floatChannelData()[0].as_buffer(frames)
                    output.write(struct.pack("<II", round(fmt.sampleRate()), len(data)))
                    output.write(data)
                    output.flush()
                except Exception as exc:
                    errors.append(exc)
                    finished.set()

            synthesizer.writeUtterance_toBufferCallback_(utterance, receive)
            deadline = time.monotonic() + 60
            while not finished.is_set():
                if time.monotonic() >= deadline:
                    raise TimeoutError("Native voice timed out")
                runloop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.012))
            if errors:
                raise errors[0]
            output.write(struct.pack("<II", 0, 0))
            output.flush()


if __name__ == "__main__":
    main()
