"""Audio alerts and system notifications for Queue Watch alarms."""
import io
import math
import tempfile
import wave
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QUrl
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon


def generate_beep_wav(frequency: float = 880.0, duration: float = 0.3, sample_rate: int = 44100) -> bytes:
    """Generate in-memory 16-bit mono PCM sine wave audio data."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        num_frames = int(sample_rate * duration)
        samples = bytearray()
        for i in range(num_frames):
            t = i / sample_rate
            # 880 Hz sine wave with decay envelope
            amp = math.sin(2.0 * math.pi * frequency * t) * (1.0 - t / duration)
            sample_val = int(amp * 32767 * 0.8)
            samples.extend(sample_val.to_bytes(2, byteorder="little", signed=True))
        wf.writeframes(samples)
    return buf.getvalue()


class AlertManager(QObject):
    """Manages audio playback and desktop notifications for queue watch alarms."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.muted: bool = False
        self._wav_file: Path | None = None
        self._effect: Any = None
        self._tray: QSystemTrayIcon | None = None

    def generate_beep_wav(self) -> bytes:
        return generate_beep_wav()

    def _ensure_sound_effect(self) -> None:
        if self._effect is not None:
            return
        try:
            from PyQt6.QtMultimedia import QSoundEffect
            wav_data = self.generate_beep_wav()
            tf = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            tf.write(wav_data)
            tf.close()
            self._wav_file = Path(tf.name)

            self._effect = QSoundEffect(self)
            self._effect.setSource(QUrl.fromLocalFile(str(self._wav_file)))
            self._effect.setVolume(1.0)
        except Exception:
            self._effect = None

    def play_alarm(self) -> None:
        """Play alarm sound effect or beep."""
        if self.muted:
            return
        self._ensure_sound_effect()
        played = False
        if self._effect is not None:
            try:
                self._effect.play()
                played = True
            except Exception:
                played = False
        if not played:
            try:
                QApplication.beep()
            except Exception:
                pass

    def notify(self, title: str, message: str) -> None:
        """Display desktop notification if available."""
        if self.muted:
            return
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                if self._tray is None:
                    self._tray = QSystemTrayIcon(self)
                    self._tray.show()
                self._tray.showMessage(title, message)
        except Exception:
            pass

    def alarm_on_event(self, event_data: dict) -> None:
        """Dispatch alarm and notification for alarm and critical events."""
        if self.muted:
            return
        event = event_data.get("event")
        sym = event_data.get("symbol") or "Instrument"
        payload = event_data.get("payload", {}) or {}

        if event == "alarm":
            reasons = ", ".join(payload.get("reasons", []))
            self.play_alarm()
            self.notify("Queue Watch: Alarm", f"{sym} queue broke: {reasons}")
        elif event == "stale":
            age_s = payload.get("age_s", 0)
            self.play_alarm()
            self.notify(
                "Queue Watch: Stale Feed",
                f"{sym} data stale for {age_s:.0f}s",
            )
        elif event == "token_warning":
            acct = payload.get("account", "?")
            reason = payload.get("reason", "")
            self.play_alarm()
            self.notify(
                "Queue Watch: Token Warning",
                f"Account {acct}: {reason}",
            )
        elif event == "trade_blocked":
            reason = payload.get("reason", "")
            self.play_alarm()
            self.notify(
                "Queue Watch: Trade Blocked",
                f"{sym}: {reason}",
            )
        elif event == "order_status" and payload.get("error"):
            self.play_alarm()
            self.notify(
                "Queue Watch: Order Error",
                f"{sym}: {payload.get('error')}",
            )
