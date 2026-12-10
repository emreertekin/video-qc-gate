# video-qc-gate

[![CI](https://github.com/emreertekin/video-qc-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/emreertekin/video-qc-gate/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/video-qc-gate)](https://pypi.org/project/video-qc-gate/)

![video-qc-gate catching a frozen shot and a silent audio track](docs/demo.jpg)

An automated **pre-delivery quality gate** for rendered and AI-generated videos.
Run it on the exact file you are about to ship; it exits non-zero when something measurable is wrong,
so it can block a render pipeline or CI job before a human ever has to watch a broken cut.

Built for pipelines that assemble videos from AI image-to-video clips, Remotion/ffmpeg renders and TTS —
where the typical defects are *a still photo pretending to be video*, dead or hissing audio, lost diacritics in
captions, and impact moments with no sound.

## What it checks

| Area | Check | Result |
|---|---|---|
| Container | `yuv420p`, common resolutions | FAIL / WARN |
| Motion | every 2 s window must have real optical-flow motion **and** enough moving area (catches "a still with one moving detail") | FAIL |
| Motion | spikes / jitter, near-black frames, colour jumps outside cuts | WARN / FAIL |
| Audio | missing or silent track (e.g. empty track from a Remotion mp4) | FAIL |
| Audio | EBU R128 loudness (-20..-11 LUFS), true peak ≤ -1 dBFS | WARN / FAIL |
| Audio | noise-like (synthetic hiss) seconds via spectral flatness, harsh HF energy, muffled sound | FAIL / WARN |
| Sync | `--hero` moments need a sub-bass hit whose onset is aligned to the visual event (-0.25..+0.10 s) | FAIL |
| Sync | visual flashes with no sound nearby | WARN |
| Text | OCR on sampled frames: mojibake, expected strings present, diacritics preserved (`--texts`) | FAIL / WARN |
| Review | contact sheet + a short manual checklist for what cannot be measured | report |

Outputs `qc_report.md`, `qc_report.json`, `contact_sheet.jpg` and OCR frames in `<video>_qc/`.

## Install

```bash
pip install video-qc-gate        # needs ffmpeg + ffprobe on PATH
```

OCR uses the built-in offline Windows OCR on Windows, or the `tesseract` CLI elsewhere (optional; skipped with a warning if absent).

## Usage

```bash
video-qc-gate final.mp4
video-qc-gate final.mp4 --texts on_screen.txt --hero 12.4 31.0 --allow-static 20-24
video-qc-gate final.mp4 --no-ocr --static-thresh 0.2
```

Exit code `0` = no FAIL. WARNs should be justified in one line in your delivery notes.

## Status

0.1.1 — extracted from a production video pipeline where it gates every delivery. Issues and PRs welcome.

## License

MIT
