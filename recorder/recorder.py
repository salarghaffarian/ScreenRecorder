import os
import queue
import subprocess
import tempfile
import threading
import time
from datetime import datetime

import numpy as np
import sounddevice as sd
import soundfile as sf

# dxcam uses DXGI Desktop Duplication — much lower latency than GDI (mss).
# Falls back to mss if dxcam is not available.
try:
    import dxcam
    HAS_DXCAM = True
except ImportError:
    HAS_DXCAM = False

if not HAS_DXCAM:
    import mss


class Recorder:
    def __init__(self):
        # ── settings — set these before calling start() ──
        self.region         = None
        self.fps            = 30
        self.audio_enabled  = True
        self.audio_device   = None
        self.webcam_enabled = False
        self.webcam_index   = 0
        self.webcam_size    = 160
        self.webcam_pos     = (20, 20)
        self.webcam_stretch = False
        self.output_dir     = os.path.expanduser('~/Videos')

        # Monitor info — main_window sets these before start()
        # monitor_index  : 0-based dxcam output index
        # monitor_offset : (left, top) of the selected monitor in virtual-desktop coords
        self.monitor_index  = 0
        self.monitor_offset = (0, 0)

        # ── callbacks ──
        self.on_finished = None
        self.on_error    = None
        self.on_warning  = None

        # ── state ──
        self.is_recording = False
        self.is_paused    = False

        self._threads     = []
        self._frame_q     = queue.Queue(maxsize=120)
        self._audio_data  = []
        self._ffmpeg_proc = None   # live encoding pipe (replaces cv2.VideoWriter)
        self._tmp_video   = None
        self._tmp_audio   = None
        self._samplerate  = 44100

        self._frame_count       = 0
        self._t_start           = None
        self._t_stop            = None
        self._actual_samplerate = self._samplerate
        self._audio_peak        = 0.0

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
        self._tmp_video = os.path.join(tmp, f'sr_vid_{stamp}.mp4')
        self._tmp_audio = os.path.join(tmp, f'sr_aud_{stamp}.wav')

        w, h = self.region['width'], self.region['height']
        self._open_encoder(w, h)
        if not self._ffmpeg_proc:
            self.is_recording = False
            return

        self._spawn(self._screen_thread)
        self._spawn(self._write_thread)
        if self.audio_enabled:
            self._spawn(self._audio_thread)

    def stop(self):
        # Record wall-clock stop time before anything else
        self._t_stop      = time.perf_counter()
        self.is_recording = False

        for t in self._threads:
            t.join(timeout=10)
        self._threads.clear()

        # Drain frames that were queued when is_recording flipped
        while not self._frame_q.empty():
            try:
                frame = self._frame_q.get_nowait()
                if self._ffmpeg_proc and self._ffmpeg_proc.stdin:
                    self._ffmpeg_proc.stdin.write(frame.tobytes())
                    self._frame_count += 1
            except queue.Empty:
                break

        # Close stdin → ffmpeg flushes and writes the final MP4
        if self._ffmpeg_proc:
            try:
                self._ffmpeg_proc.stdin.close()
                self._ffmpeg_proc.wait(timeout=60)
            except Exception:
                try:
                    self._ffmpeg_proc.kill()
                except Exception:
                    pass
            self._ffmpeg_proc = None

        threading.Thread(target=self._finish, daemon=True).start()

    def pause(self):
        self.is_paused = True

    def resume(self):
        self.is_paused = False

    # ── encoder ────────────────────────────────────────────────────────────────

    def _open_encoder(self, w, h):
        """Open an ffmpeg stdin pipe for real-time H.264 encoding into a temp MP4."""
        ffmpeg = self._ffmpeg_exe()
        cmd = [
            ffmpeg, '-y',
            # Input: raw BGR frames coming from stdin
            '-f', 'rawvideo', '-vcodec', 'rawvideo',
            '-pix_fmt', 'bgr24',
            '-s', f'{w}x{h}',
            '-r', str(self.fps),
            '-i', 'pipe:0',
            # Output: H.264 MP4 — ultrafast for low encoding latency during capture
            '-vcodec', 'libx264',
            '-preset', 'ultrafast',
            '-crf', '18',
            '-pix_fmt', 'yuv420p',
            self._tmp_video,
        ]
        try:
            self._ffmpeg_proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            self._ffmpeg_proc = None
            if self.on_error:
                self.on_error(
                    f'Could not start video encoder.\n'
                    f'Make sure ffmpeg is available.\n\n{exc}')

    # ── recording threads ──────────────────────────────────────────────────────

    def _screen_thread(self):
        interval = 1.0 / self.fps
        next_t   = time.perf_counter()

        if HAS_DXCAM:
            self._screen_thread_dxcam(interval, next_t)
        else:
            self._screen_thread_mss(interval, next_t)

    def _screen_thread_dxcam(self, interval, next_t):
        """Capture via DXGI Desktop Duplication (dxcam) — ~1-3 ms latency."""
        r      = self.region
        ox, oy = self.monitor_offset
        # dxcam region is relative to the selected output's top-left corner
        region = (
            r['left']  - ox,
            r['top']   - oy,
            r['left']  - ox + r['width'],
            r['top']   - oy + r['height'],
        )
        cam        = dxcam.create(output_idx=self.monitor_index, output_color='BGR')
        last_frame = None
        try:
            while self.is_recording:
                now = time.perf_counter()
                if self.is_paused:
                    next_t = now + interval
                    time.sleep(0.05)
                    continue
                if now < next_t:
                    time.sleep(max(0, next_t - now - 0.001))
                    continue
                frame = cam.grab(region=region)
                if frame is None:
                    frame = last_frame   # screen unchanged — reuse previous
                if frame is not None:
                    last_frame = frame
                    try:
                        self._frame_q.put_nowait(frame)
                    except queue.Full:
                        pass
                next_t = max(next_t + interval, now)
        finally:
            del cam

    def _screen_thread_mss(self, interval, next_t):
        """Fallback capture via GDI BitBlt (mss)."""
        import cv2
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
                frame = cv2.cvtColor(
                    np.array(sct.grab(self.region)), cv2.COLOR_BGRA2BGR)
                try:
                    self._frame_q.put_nowait(frame)
                except queue.Full:
                    pass
                next_t = max(next_t + interval, now)

    def _write_thread(self):
        while self.is_recording or not self._frame_q.empty():
            try:
                frame = self._frame_q.get(timeout=0.1)
                if self._ffmpeg_proc and self._ffmpeg_proc.stdin:
                    self._ffmpeg_proc.stdin.write(frame.tobytes())
                self._frame_count += 1
            except queue.Empty:
                continue

    def _audio_thread(self):
        dev, channels, samplerate = self._resolve_audio_device()
        if channels is None:
            return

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

    @staticmethod
    def _ffmpeg_exe():
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return 'ffmpeg'

    def _mux(self, has_audio, out):
        """Mux the pre-encoded H.264 temp MP4 with WAV audio.
        Video is already encoded — just stream-copy it; only audio needs encoding."""
        ffmpeg = self._ffmpeg_exe()
        cmd    = [ffmpeg, '-y', '-i', self._tmp_video]
        if has_audio:
            cmd += ['-i', self._tmp_audio,
                    '-c:v', 'copy', '-c:a', 'aac', '-shortest']
        else:
            cmd += ['-c', 'copy']
        cmd.append(out)

        try:
            result = subprocess.run(cmd, capture_output=True, timeout=120)
            if result.returncode != 0:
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
