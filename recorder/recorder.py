import os
import queue
import subprocess
import tempfile
import threading
import time
from datetime import datetime

import cv2
import mss
import numpy as np
import sounddevice as sd
import soundfile as sf


class Recorder:
    def __init__(self):
        # ── settings — set these before calling start() ──
        self.region         = None
        self.fps            = 30
        self.audio_enabled  = True
        self.audio_device   = None
        self.webcam_enabled = False   # screen-capture handles the webcam overlay
        self.webcam_index   = 0
        self.webcam_size    = 160
        self.webcam_pos     = (20, 20)
        self.webcam_stretch = False
        self.output_dir     = os.path.expanduser('~/Videos')

        # ── callbacks ──
        self.on_finished = None
        self.on_error    = None
        self.on_warning  = None   # non-fatal issues (e.g. mic empty)

        # ── state ──
        self.is_recording = False
        self.is_paused    = False

        self._threads    = []
        self._frame_q    = queue.Queue(maxsize=120)
        self._audio_data = []
        self._writer     = None
        self._tmp_video  = None
        self._tmp_audio  = None
        self._samplerate = 44100

        self._frame_count       = 0
        self._t_start           = None   # wall-clock when start() is called
        self._t_stop            = None   # wall-clock when stop() is called
        self._actual_samplerate = self._samplerate
        self._audio_peak        = 0.0    # rolling peak level for the GUI meter

    # ── public ─────────────────────────────────────────────────────────────────

    def start(self):
        self.is_recording = True
        self.is_paused    = False
        self._audio_data  = []
        self._frame_count = 0
        self._t_start     = time.perf_counter()
        self._t_stop      = None
        self._audio_peak  = 0.0

        tmp   = tempfile.gettempdir()
        stamp = int(time.time())
        self._tmp_video = os.path.join(tmp, f'sr_vid_{stamp}.avi')
        self._tmp_audio = os.path.join(tmp, f'sr_aud_{stamp}.wav')

        w, h = self.region['width'], self.region['height']
        fourcc = cv2.VideoWriter_fourcc(*'MJPG')
        self._writer = cv2.VideoWriter(self._tmp_video, fourcc, self.fps, (w, h))
        if not self._writer.isOpened():
            self.is_recording = False
            if self.on_error:
                self.on_error('Could not open video writer.\n'
                              'Make sure OpenCV is installed correctly.')
            return

        self._spawn(self._screen_thread)
        self._spawn(self._write_thread)
        if self.audio_enabled:
            self._spawn(self._audio_thread)

    def stop(self):
        # Record wall-clock stop time before anything else so _actual_fps() is accurate
        self._t_stop      = time.perf_counter()
        self.is_recording = False

        for t in self._threads:
            t.join(timeout=10)
        self._threads.clear()

        # Drain frames that were already queued when is_recording flipped
        while not self._frame_q.empty():
            try:
                frame = self._frame_q.get_nowait()
                if self._writer:
                    self._writer.write(frame)
                    self._frame_count += 1
            except queue.Empty:
                break

        if self._writer:
            self._writer.release()
            self._writer = None

        threading.Thread(target=self._finish, daemon=True).start()

    def pause(self):
        self.is_paused = True

    def resume(self):
        self.is_paused = False

    # ── recording threads ──────────────────────────────────────────────────────

    def _screen_thread(self):
        interval = 1.0 / self.fps
        next_t   = time.perf_counter()
        with mss.MSS() as sct:
            while self.is_recording:
                now = time.perf_counter()
                if self.is_paused:
                    next_t = now + interval
                    time.sleep(0.05)
                    continue
                if now < next_t:
                    time.sleep(max(0, next_t - now - 0.001))
                    continue
                frame = cv2.cvtColor(np.array(sct.grab(self.region)),
                                     cv2.COLOR_BGRA2BGR)
                try:
                    self._frame_q.put_nowait(frame)
                except queue.Full:
                    pass   # drop rather than block
                next_t = max(next_t + interval, now)

    def _write_thread(self):
        while self.is_recording or not self._frame_q.empty():
            try:
                frame = self._frame_q.get(timeout=0.1)
                self._writer.write(frame)
                self._frame_count += 1
            except queue.Empty:
                continue

    def _audio_thread(self):
        dev, channels, samplerate = self._resolve_audio_device()
        if channels is None:
            return   # error already reported

        self._actual_samplerate = samplerate

        def _cb(indata, *_):
            if not self.is_paused:
                self._audio_data.append(indata.copy())
                peak = float(np.abs(indata).max())
                if peak > self._audio_peak:
                    self._audio_peak = peak

        try:
            with sd.InputStream(samplerate=samplerate, channels=channels,
                                device=dev, callback=_cb):
                while self.is_recording:
                    time.sleep(0.1)
        except Exception as exc:
            if self.on_error:
                self.on_error(f'Audio stream error: {exc}')

    def _resolve_audio_device(self):
        """
        Try the user-selected device first, then the system default.
        Returns (device, channels, samplerate) or (None, None, None) on failure.
        """
        # Candidates: explicit selection first, then system default as fallback
        candidates = [self.audio_device]
        if self.audio_device is not None:
            candidates.append(None)

        for dev in candidates:
            try:
                info = sd.query_devices(dev)
                if int(info['max_input_channels']) < 1:
                    continue
                channels  = min(2, int(info['max_input_channels']))
                native_sr = int(info.get('default_samplerate', 48000))
                for sr in [native_sr, 48000, 44100, 16000]:
                    try:
                        sd.check_input_settings(
                            device=dev, channels=channels, samplerate=sr)
                        return dev, channels, sr
                    except Exception:
                        continue
            except Exception:
                continue

        if self.on_error:
            self.on_error(
                'No working microphone found.\n\n'
                'Things to check:\n'
                '1. Windows Settings → Privacy & Security → Microphone\n'
                '   • "Microphone access" must be ON\n'
                '   • "Let desktop apps access your microphone" must be ON\n'
                '2. In the app, try selecting a different input device\n'
                '3. Make sure the headset is set as the Default Recording\n'
                '   Device in Windows Sound Settings (right-click speaker\n'
                '   icon → Sound settings → Choose input device)')
        return None, None, None

    # ── post-processing ────────────────────────────────────────────────────────

    def _finish(self):
        out       = self._output_path()
        has_audio = self.audio_enabled and bool(self._audio_data)

        if self.audio_enabled and not self._audio_data:
            cb = self.on_warning or self.on_error
            if cb:
                cb('Microphone was enabled but no audio was captured.\n'
                   'The video was saved without sound.\n\n'
                   'Check:\n'
                   '  • Windows Settings → Privacy → Microphone → '
                   'let desktop apps access microphone\n'
                   '  • The correct input device is selected in the app\n'
                   '  • The device is not muted in Windows Sound Settings')

        if has_audio:
            sf.write(self._tmp_audio,
                     np.concatenate(self._audio_data, axis=0),
                     self._actual_samplerate)

        if not self._mux(has_audio, out):
            import shutil
            out = out.replace('.mp4', '.avi')
            try:
                shutil.copy(self._tmp_video, out)
            except OSError as exc:
                if self.on_error:
                    self.on_error(f'Could not save file: {exc}')
                self._cleanup()
                return

        self._cleanup()
        if self.on_finished:
            self.on_finished(out)

    def _actual_fps(self):
        """Compute true capture rate from wall-clock duration / frame count."""
        if (self._t_stop is not None and
                self._t_start is not None and
                self._frame_count > 0 and
                self._t_stop > self._t_start):
            fps = self._frame_count / (self._t_stop - self._t_start)
            return max(1.0, min(fps, float(self.fps) * 2.0))
        return float(self.fps)

    @staticmethod
    def _ffmpeg_exe():
        """Return the ffmpeg binary path, using imageio-ffmpeg's bundled build."""
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return 'ffmpeg'   # fall back to whatever is on PATH

    def _mux(self, has_audio, out):
        actual  = self._actual_fps()
        ffmpeg  = self._ffmpeg_exe()

        # -r before -i tells ffmpeg to ignore the fps stored in the AVI header
        # and treat the input as having `actual` fps (the true wall-clock rate).
        cmd = [ffmpeg, '-y',
               '-r', f'{actual:.4f}',
               '-i', self._tmp_video]
        if has_audio:
            cmd += ['-i', self._tmp_audio]
        cmd += ['-c:v', 'libx264', '-preset', 'fast', '-crf', '23',
                '-pix_fmt', 'yuv420p']
        if has_audio:
            cmd += ['-c:a', 'aac', '-shortest']
        cmd.append(out)

        try:
            result = subprocess.run(cmd, capture_output=True, timeout=600)
            if result.returncode != 0:
                # Write error details next to the output for diagnosis
                try:
                    log = out.rsplit('.', 1)[0] + '_error.txt'
                    with open(log, 'w', encoding='utf-8') as f:
                        f.write(' '.join(cmd) + '\n\n')
                        f.write(result.stderr.decode('utf-8', errors='replace'))
                except OSError:
                    pass
            return result.returncode == 0
        except Exception:
            return False

    def _output_path(self):
        name = datetime.now().strftime('recording_%Y%m%d_%H%M%S.mp4')
        return os.path.join(self.output_dir, name)

    def _cleanup(self):
        for f in (self._tmp_video, self._tmp_audio):
            try:
                if f and os.path.exists(f):
                    os.remove(f)
            except OSError:
                pass

    def _spawn(self, target):
        t = threading.Thread(target=target, daemon=True)
        t.start()
        self._threads.append(t)
