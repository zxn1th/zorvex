"""Require sustained non-echo speech, retaining its onset for transcription."""
class BargeInGate:
    def __init__(self):
        self.reset()

    def reset(self):
        self._chunks = []
        self._samples = 0
        self._fired = False

    def feed(self, data, is_speech, required_duration_s, sample_rate=16000):
        """Count PCM16 audio time, independent of capture block size.

        Shorter hardware blocks must not shorten the evidence needed to stop
        playback. Keep the accepted onset so the user's first words survive.
        """
        if self._fired:
            return None
        if not is_speech:
            self._chunks.clear()
            self._samples = 0
            return None
        samples = len(data) // 2
        if not samples:
            return None
        self._chunks.append(data)
        self._samples += samples
        if self._samples < max(1, required_duration_s * sample_rate):
            return None
        self._fired = True
        result, self._chunks = self._chunks, []
        return result
