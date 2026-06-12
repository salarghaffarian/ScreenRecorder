# ScreenRecorder

A Windows screen recorder with multi-monitor support, webcam overlay, background blur, and fast MP4 output.

## Features

- Record any monitor or a custom drawn region
- Webcam overlay with circular preview and optional background blur (MediaPipe)
- Audio recording from any input device
- Fast MP4 save via MKV intermediate + single-pass mux
- Multi-monitor support with correct DXGI output mapping

## Requirements

- Windows 10/11
- Python 3.12+
- See `requirements.txt` for dependencies

## Run

```bash
python main.py
```

