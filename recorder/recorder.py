import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

import numpy as np
import sounddevice as sd
import soundfile as sf

try:
    import dxcam
    HAS_DXCAM = True
except ImportError:
    HAS_DXCAM = False

if not HAS_DXCAM:
    import mss

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0


def _find_dxcam_output(target_left: int, target_top: int):
    """Return (device_idx, output_idx) for the monitor whose DXGI DesktopCoordinates
    origin matches (target_left, target_top). Both mss and DXGI use physical pixel
    virtual-desktop coordinates so direct comparison works.
    Returns (0, None) as a fallback — dxcam then picks the primary output."""
    try:
        factory = dxcam.__dict__.get('__factory')
        if factory is None or not hasattr(factory, 'outputs'):
            return 0, None
        for didx, outputs in enumerate(factory.outputs):
            for oidx, output in enumerate(outputs):
                dc = output.desc.DesktopCoordinates
                if dc.left == target_left and dc.top == target_top:
                    return didx, oidx
    except Exception:
        pass
    return 0, None


class Recorder:
    def __init__(self):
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

        self.monitor_index      = 0
        self.monitor_offset     = (0, 0)
        self._dxcam_device_idx  = 0
        self._dxcam_output_idx  = None  # None → dxcam picks primary

        self.on_finished = None
        self.on_error    = None
        self.on_warning  = None

        self.is_recording = False
        self.is_paused    = False

        self._threads     = []
        self._frame_q     = queue.Queue(maxsize=120)
        self._ffmpeg_proc = None
        self._tmp_video   = None
        self._tmp_audio   = None
        self._out_path    = None
        self._samplerate  = 44100

        self._frame_count        = 0
        self._t_start            = None
        self._t_stop             = None
        self._actual_samplerate  = self._samplerate
        self._audio_peak         = 0.0
        self._audio_captured     = False
        self._ffmpeg_stderr_path = None
        self._ffmpeg_stderr_f    = None
        self._enc_w              = 0
        self._enc_h              = 0

    # ── debug log ──────────────────────────────────────────────────────────────

    def _dlog(self, msg: str):
        pass

    # ── public ─────────────────────────────────────────────────────────────────

    def start(self):
        self.is_recording    = True
        self.is_paused       = False
        self._frame_count    = 0
        self._t_start        = time.perf_counter()
        self._t_stop         = None
        self._audio_peak     = 0.0
        self._audio_captured = False

        tmp   = tempfile.gettempdir()
        stamp = int(time.time())

        self._out_path  = self._output_path()
        self._tmp_audio = os.path.join(tmp, f'sr_aud_{stamp}.wav')

        if self.audio_enabled:
            # Use MKV for the temp file: streaming container, no moov-atom
            # finalization, ffmpeg closes it instantly and can read it back fine.
            self._tmp_video = os.path.join(tmp, f'sr_vid_{stamp}.mkv')
        else:
            # No audio — encode directly to the output file; nothing to copy later.
            self._tmp_video = self._out_path

        w, h = self.region['width'], self.region['height']

        # Resolve the correct dxcam output by matching the monitor's virtual
        # desktop origin.  mss and DXGI both use physical-pixel desktop coords
        # so a direct left/top comparison finds the right adapter+output pair
        # regardless of how dxcam orders its outputs.
        if HAS_DXCAM:
            ox, oy = self.monitor_offset
            self._dxcam_device_idx, self._dxcam_output_idx = _find_dxcam_output(ox, oy)
            self._dlog(f'  monitor offset=({ox},{oy}) → '
                       f'dxcam device={self._dxcam_device_idx} output={self._dxcam_output_idx}')

        # Clamp the recording region to the monitor's physical pixel bounds.
        # self.region may be in logical (DPI-scaled) coordinates but dxcam
        # validates against physical pixels — use cam.width/height as the
        # authoritative bounds so we never pass an out-of-range region.
        if HAS_DXCAM:
            try:
                _probe = dxcam.create(device_idx=self._dxcam_device_idx,
                                      output_idx=self._dxcam_output_idx,
                                      output_color='BGR')
                mon_pw, mon_ph = _probe.width, _probe.height
                _probe.release()
                del _probe
            except Exception as _exc:
                self._dlog(f'  region-probe failed: {_exc}')
                mon_pw = mon_ph = 0

            if mon_pw > 0 and mon_ph > 0:
                rl = max(0, self.region['left'] - ox)
                rt = max(0, self.region['top']  - oy)
                rr = min(mon_pw, rl + w)
                rb = min(mon_ph, rt + h)
                if rr > rl and rb > rt:
                    w, h = rr - rl, rb - rt
                    self.region = {'left': rl + ox, 'top': rt + oy,
                                   'width': w, 'height': h}
                    self._dlog(f'  region clamped to {w}x{h}  (mon={mon_pw}x{mon_ph})')

        # Hardware encoders require even width/height for YUV420p.
        # Round down in Python and crop frames to match — no ffmpeg filter needed.
        w = w - (w % 2)
        h = h - (h % 2)
        self._enc_w = w
        self._enc_h = h
        self._dlog(f'START  out={self._out_path}  tmp_v={self._tmp_video}  '
                   f'audio={self.audio_enabled}  size={w}x{h}')

        self._open_encoder(w, h)
        if not self._ffmpeg_proc:
            self.is_recording = False
            return

        self._spawn(self._screen_thread)
        self._spawn(self._write_thread)
        if self.audio_enabled:
            self._spawn(self._audio_thread)

    def stop(self):
        self._t_stop      = time.perf_counter()
        self.is_recording = False
        self._dlog('STOP called — joining threads')

        for i, t in enumerate(self._threads):
            t0 = time.perf_counter()
            t.join(timeout=5)
            elapsed = time.perf_counter() - t0
            alive   = t.is_alive()
            self._dlog(f'  thread[{i}] join done  elapsed={elapsed:.2f}s  still_alive={alive}')
        self._threads.clear()

        # Drain frames that arrived just as is_recording flipped.
        drained = 0
        while not self._frame_q.empty():
            try:
                frame = self._frame_q.get_nowait()
                if self._ffmpeg_proc and self._ffmpeg_proc.stdin:
                    self._ffmpeg_proc.stdin.write(frame.tobytes())
                    self._frame_count += 1
                    drained += 1
            except queue.Empty:
                break
        if drained:
            self._dlog(f'  drained {drained} extra frames from queue')

        if self._ffmpeg_proc:
            self._dlog('  closing ffmpeg stdin...')
            t0 = time.perf_counter()
            try:
                self._ffmpeg_proc.stdin.close()
            except Exception as e:
                self._dlog(f'  stdin.close() error: {e}')

            # Wait for ffmpeg to finalise, but cap it tightly.
            # A 17-second recording at ultrafast should finish in < 3 s.
            done = False
            for _ in range(80):          # up to 8 s in 0.1 s steps
                if self._ffmpeg_proc.poll() is not None:
                    done = True
                    break
                time.sleep(0.1)

            elapsed = time.perf_counter() - t0
            if not done:
                self._dlog(f'  ffmpeg still running after {elapsed:.1f}s — killing')
                try:
                    self._ffmpeg_proc.kill()
                    self._ffmpeg_proc.wait(timeout=3)
                except Exception as e:
                    self._dlog(f'  kill error: {e}')
            else:
                self._dlog(f'  ffmpeg exited  code={self._ffmpeg_proc.returncode}'
                           f'  elapsed={elapsed:.2f}s')

            self._flush_encoder_stderr()

            self._ffmpeg_proc = None

        threading.Thread(target=self._finish, daemon=True).start()

    def pause(self):
        self.is_paused = True

    def resume(self):
        self.is_paused = False

    # ── encoder ────────────────────────────────────────────────────────────────

    def _open_encoder(self, w, h):
        ffmpeg          = self._ffmpeg_exe()
        encoder, e_args = 'libx264', ['-preset', 'ultrafast', '-crf', '18']
        self._dlog(f'  encoder={encoder}  size={w}x{h}')

        cmd = [
            ffmpeg, '-y',
            '-f', 'rawvideo', '-vcodec', 'rawvideo',
            '-pix_fmt', 'bgr24',
            '-s', f'{w}x{h}',
            '-r', str(self.fps),
            '-i', 'pipe:0',
            '-vcodec', encoder, *e_args,
            '-pix_fmt', 'yuv420p',
            self._tmp_video,
        ]

        # Redirect ffmpeg stderr to a temp file so we can log it on exit without
        # risking a pipe-buffer deadlock during a long recording.
        tmp = tempfile.gettempdir()
        self._ffmpeg_stderr_path = os.path.join(tmp, f'sr_ffenc_{int(time.time())}.log')
        try:
            self._ffmpeg_stderr_f = open(self._ffmpeg_stderr_path, 'w', encoding='utf-8')
        except OSError:
            self._ffmpeg_stderr_f = subprocess.DEVNULL

        try:
            self._ffmpeg_proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=self._ffmpeg_stderr_f,
                creationflags=_NO_WINDOW,
            )
            self._dlog(f'  ffmpeg pid={self._ffmpeg_proc.pid}')
        except Exception as exc:
            self._ffmpeg_proc = None
            self._dlog(f'  ffmpeg launch FAILED: {exc}')
            if self.on_error:
                self.on_error(
                    f'Could not start video encoder.\n'
                    f'Make sure ffmpeg is available.\n\n{exc}')

    def _flush_encoder_stderr(self):
        """Close and write the ffmpeg encoder stderr log, then delete the temp file."""
        try:
            if self._ffmpeg_stderr_f and self._ffmpeg_stderr_f is not subprocess.DEVNULL:
                self._ffmpeg_stderr_f.close()
                self._ffmpeg_stderr_f = None
            if self._ffmpeg_stderr_path and os.path.exists(self._ffmpeg_stderr_path):
                with open(self._ffmpeg_stderr_path, encoding='utf-8', errors='replace') as fh:
                    enc_stderr = fh.read().strip()
                if enc_stderr:
                    self._dlog(f'  ffmpeg encoder stderr (tail):\n{enc_stderr[-600:]}')
                os.remove(self._ffmpeg_stderr_path)
                self._ffmpeg_stderr_path = None
        except Exception as e:
            self._dlog(f'  could not read ffmpeg stderr: {e}')

    # ── recording threads ──────────────────────────────────────────────────────

    def _screen_thread(self):
        interval = 1.0 / self.fps
        next_t   = time.perf_counter()
        if HAS_DXCAM:
            self._screen_thread_dxcam(interval, next_t)
        else:
            self._screen_thread_mss(interval, next_t)

    def _screen_thread_dxcam(self, interval, next_t):
        grabbed = 0
        try:
            r      = self.region
            ox, oy = self.monitor_offset
            region = (
                r['left']  - ox,
                r['top']   - oy,
                r['left']  - ox + r['width'],
                r['top']   - oy + r['height'],
            )
            self._dlog(f'  dxcam region={region}  '
                       f'device={self._dxcam_device_idx} output={self._dxcam_output_idx}')
            cam = dxcam.create(device_idx=self._dxcam_device_idx,
                               output_idx=self._dxcam_output_idx,
                               output_color='BGR')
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
                        frame = last_frame
                    if frame is not None:
                        last_frame = frame
                        grabbed += 1
                        try:
                            self._frame_q.put_nowait(frame)
                        except queue.Full:
                            pass
                    next_t = max(next_t + interval, now)
            finally:
                del cam
        except Exception as exc:
            import traceback
            self._dlog(f'  SCREEN THREAD EXCEPTION: {exc}\n{traceback.format_exc()}')
        finally:
            self._dlog(f'  screen thread done  grabbed={grabbed}')

    def _screen_thread_mss(self, interval, next_t):
        import cv2
        with mss.mss() as sct:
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
        ew, eh = self._enc_w, self._enc_h
        written = 0
        self._dlog(f'  write thread start  enc={ew}x{eh}')
        while self.is_recording or not self._frame_q.empty():
            try:
                frame = self._frame_q.get(timeout=0.1)
                # Crop to the even dimensions we told ffmpeg to expect.
                if frame.shape[1] != ew or frame.shape[0] != eh:
                    frame = frame[:eh, :ew]
                if self._ffmpeg_proc and self._ffmpeg_proc.stdin:
                    self._ffmpeg_proc.stdin.write(frame.tobytes())
                written += 1
                self._frame_count += 1
                if written == 1:
                    self._dlog(f'  first frame written  shape={frame.shape}')
            except queue.Empty:
                continue
            except OSError as exc:
                # Broken pipe — ffmpeg died during recording.
                self._dlog(f'  WRITE ERROR after {written} frames (ffmpeg died?): {exc}')
                while self.is_recording:
                    try:
                        self._frame_q.get_nowait()
                    except queue.Empty:
                        time.sleep(0.05)
                return
        self._dlog(f'  write thread done  written={written}')

    def _audio_thread(self):
        """Capture audio with sounddevice; stream to WAV on disk every ~100 ms."""
        dev, channels, samplerate = self._resolve_audio_device()
        if channels is None:
            return

        self._actual_samplerate = samplerate
        self._dlog(f'  audio dev={dev}  ch={channels}  sr={samplerate}')

        buf = []

        def _cb(indata, *_):
            if not self.is_paused:
                buf.append(indata.copy())
                peak = float(np.abs(indata).max())
                if peak > self._audio_peak:
                    self._audio_peak = peak

        try:
            with sf.SoundFile(self._tmp_audio, mode='w',
                              samplerate=samplerate,
                              channels=channels) as wav_file:
                try:
                    with sd.InputStream(samplerate=samplerate,
                                        channels=channels,
                                        device=dev,
                                        callback=_cb):
                        while self.is_recording:
                            time.sleep(0.1)
                            if buf:
                                chunks, buf = buf, []
                                wav_file.write(np.concatenate(chunks, axis=0))
                                self._audio_captured = True
                except Exception as exc:
                    self._dlog(f'  audio stream error: {exc}')
                    if self.on_error:
                        self.on_error(f'Audio stream error: {exc}')

                if buf:
                    wav_file.write(np.concatenate(buf, axis=0))
                    self._audio_captured = True

        except Exception as exc:
            self._dlog(f'  audio file open error: {exc}')
            if self.on_error:
                self.on_error(f'Could not open audio file: {exc}')

        self._dlog(f'  audio thread done  captured={self._audio_captured}')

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
        out       = self._out_path
        has_audio = self.audio_enabled and self._audio_captured
        self._dlog(f'FINISH  has_audio={has_audio}  tmp_v={self._tmp_video}  out={out}')

        if self.audio_enabled and not self._audio_captured:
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
            self._dlog('  mux start')
            t0 = time.perf_counter()
            ok = self._mux(out)
            self._dlog(f'  mux done  ok={ok}  elapsed={time.perf_counter()-t0:.2f}s')
            if not ok:
                try:
                    if self._tmp_video != out:
                        shutil.move(self._tmp_video, out)
                        self._tmp_video = None
                except OSError as exc:
                    if self.on_error:
                        self.on_error(f'Could not save file: {exc}')
                    self._cleanup()
                    return
        else:
            if self._tmp_video != out:
                self._dlog('  moving temp video to output')
                t0 = time.perf_counter()
                try:
                    shutil.move(self._tmp_video, out)
                    self._tmp_video = None
                    self._dlog(f'  move done  elapsed={time.perf_counter()-t0:.2f}s')
                except OSError as exc:
                    if self.on_error:
                        self.on_error(f'Could not save file: {exc}')
                    self._cleanup()
                    return

        self._cleanup()
        self._dlog('DONE  calling on_finished')
        if self.on_finished:
            self.on_finished(out)

    @staticmethod
    def _ffmpeg_exe():
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return 'ffmpeg'

    def _mux(self, out):
        """Combine pre-encoded temp video with WAV audio into final MP4."""
        ffmpeg = self._ffmpeg_exe()
        cmd = [
            ffmpeg, '-y',
            '-i', self._tmp_video,
            '-i', self._tmp_audio,
            '-c:v', 'copy',
            '-c:a', 'aac',
            '-shortest',
            out,
        ]
        self._dlog(f'  mux cmd: {" ".join(cmd)}')
        try:
            result = subprocess.run(
                cmd, capture_output=True, timeout=120,
                creationflags=_NO_WINDOW,
            )
            return result.returncode == 0
        except Exception as exc:
            self._dlog(f'  mux exception: {exc}')
            return False

    def _output_path(self):
        os.makedirs(self.output_dir, exist_ok=True)
        name = datetime.now().strftime('recording_%Y%m%d_%H%M%S.mp4')
        return os.path.join(self.output_dir, name)

    def _cleanup(self):
        for f in (self._tmp_video, self._tmp_audio):
            if f and f != self._out_path:
                try:
                    if os.path.exists(f):
                        os.remove(f)
                except OSError:
                    pass

    def _spawn(self, target):
        t = threading.Thread(target=target, daemon=True)
        t.start()
        self._threads.append(t)
