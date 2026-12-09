#!/usr/bin/env python
"""video-qc-gate — an automated pre-delivery quality gate for rendered videos.
Everything that can be measured, is. Run it on the EXACT file you plan to deliver.

Usage: video-qc-gate <video> [--out DIR] [--texts texts.txt] [--hero SEC ...] [--allow-static T0-T1 ...]
  --texts   file, one on-screen string per line (UTF-8). Each must be found by OCR, diacritics exact.
  --hero    timestamps (s) of hero moments: needs a sub-bass hit AND a visual flash/jolt within tolerance.
  --allow-static  intentional holds (e.g. 20-24) exempt from the static-shot rule.
Exit 0 = no FAIL. FAILs block delivery; WARNs need a one-line justification in the report.
Needs: ffmpeg/ffprobe on PATH, numpy, opencv-python, Pillow.
OCR: Windows built-in OCR (offline) or, on other platforms, the `tesseract` CLI if installed; otherwise OCR checks are skipped.
"""
from fractions import Fraction
import argparse, json, os, re, shutil, subprocess, sys, hashlib
import cv2
import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
MOJI = re.compile("Ã|Ä[±°]|Å[ŸžŞ]|â€|Â[· -¿]")
TR_UP = str.maketrans("iı", "İI")

def run(cmd): return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")

def probe(path):
    return json.loads(run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]).stdout)

def decode_audio(path, sr=22050):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True)
    return np.frombuffer(r.stdout, dtype=np.float32), sr

def ebur(path):
    t = run(["ffmpeg", "-nostats", "-i", path, "-af", "ebur128=peak=true", "-vn", "-f", "null", "-"]).stderr
    blk = t[t.rfind("Summary:"):] if "Summary:" in t else ""
    g = lambda rx: (lambda m: float(m.group(1)) if m else None)(re.search(rx, blk))
    return g(r"I:\s+(-?[\d.]+)\s+LUFS"), g(r"Peak:\s+(-?[\d.]+)\s+dBFS"), g(r"LRA:\s+(-?[\d.]+)\s+LU")

def edit1(a, b):  # True if edit distance <= 1
    if abs(len(a) - len(b)) > 1: return False
    if a == b: return True
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]: i += 1
    return a[i + 1:] == b[i:] or a[i:] == b[i + 1:] or a[i + 1:] == b[i + 1:]

def contains_fuzzy(hay, needle):
    n = len(needle)
    return any(edit1(hay[i:i + n + d], needle) for i in range(max(1, len(hay) - n + 2)) for d in (-1, 0, 1) if i + n + d <= len(hay))

def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("video"); ap.add_argument("--out"); ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--texts"); ap.add_argument("--hero", type=float, nargs="*", default=[])
    ap.add_argument("--allow-static", nargs="*", default=[])
    ap.add_argument("--cover-thresh", type=float, default=0.35, help="min fraction of the frame that moves in any 2 s window (a still with one moving detail is not video)")
    ap.add_argument("--static-thresh", type=float, default=0.25, help="min mean optical-flow px per 6fps sample in any 2 s window")
    ap.add_argument("--no-ocr", action="store_true", help="skip on-screen text OCR")
    ap.add_argument("--ocr-lang", default="eng", help="tesseract language code(s), e.g. eng+tur (non-Windows only)")
    a = ap.parse_args()
    out = a.out or os.path.splitext(a.video)[0] + "_qc"
    os.makedirs(out, exist_ok=True)
    fails, warns, info = [], [], []
    sha = hashlib.sha256(open(a.video, "rb").read()).hexdigest()[:16]

    meta = probe(a.video)
    vs = next((s for s in meta["streams"] if s["codec_type"] == "video"), None)
    au = next((s for s in meta["streams"] if s["codec_type"] == "audio"), None)
    if not vs: print("FAIL: no video stream"); sys.exit(1)
    w, h = int(vs["width"]), int(vs["height"])
    fr = float(Fraction(vs["r_frame_rate"])); dur = float(meta["format"].get("duration", 0))
    info.append(f"{w}x{h} @ {fr:.2f} fps, {dur:.1f}s, {vs['codec_name']}, {vs.get('pix_fmt')}, sha {sha}")
    if vs.get("pix_fmt") != "yuv420p": fails.append(f"pix_fmt {vs.get('pix_fmt')} (must be yuv420p; fix range with scale=in_range=full:out_range=tv)")
    if (w, h) not in [(1920, 1080), (1080, 1920), (3840, 2160), (2160, 3840)]: warns.append(f"unusual resolution {w}x{h}")

    # ---------- video pass: motion per window, colour, flashes, frames for OCR/sheet ----------
    cap = cv2.VideoCapture(a.video); total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    sps = 6.0; step = max(1, int(round(fr / sps)))
    prev = None; mags = []; covs = []; times = []; lum = []; rgb = []; cuts = []; idx = 0
    while True:
        ok, f = cap.read()
        if not ok: break
        if idx % step == 0:
            sm = cv2.resize(f, (320, int(320 * h / w))); g = cv2.cvtColor(sm, cv2.COLOR_BGR2GRAY)
            times.append(idx / fr); lum.append(float(g.mean())); rgb.append(sm.reshape(-1, 3).mean(0)[::-1])
            if prev is None: mags.append(np.nan); covs.append(np.nan)
            else:
                diff = float(np.abs(g.astype(np.int16) - prev.astype(np.int16)).mean())
                if diff > 40: cuts.append(idx / fr); mags.append(np.nan); covs.append(np.nan)
                else:
                    fl = cv2.calcOpticalFlowFarneback(prev, g, None, 0.5, 3, 15, 3, 5, 1.2, 0)
                    nm = np.linalg.norm(fl, axis=2); mags.append(float(nm.mean())); covs.append(float((nm > 0.12).mean()))
            prev = g
        idx += 1
    cap.release()
    mags = np.array(mags); covs = np.array(covs); times = np.array(times); lum = np.array(lum)
    valid = mags[~np.isnan(mags)]; mean_m = float(valid.mean()) if len(valid) else 0.0
    info.append(f"motion mean {mean_m:.2f} px/sample, hard cuts {len(cuts)}")
    # static-window rule: every 2 s window must show real motion (stills must be brought alive with camera/parallax/light)
    allow = []
    for s in a.allow_static:
        m = re.match(r"([\d.]+)-([\d.]+)", s); allow.append((float(m.group(1)), float(m.group(2)))) if m else None
    win = int(2 * sps); prof = []; cprof = []; bad_static = []
    for i in range(0, max(1, len(mags) - win + 1), max(1, win // 2)):
        seg = mags[i:i + win]; seg = seg[~np.isnan(seg)]
        t0 = times[i]; v = float(seg.mean()) if len(seg) else 0.0; prof.append((t0, v))
        cs = covs[i:i + win]; cs = cs[~np.isnan(cs)]; cv_ = float(cs.mean()) if len(cs) else 0.0; cprof.append(cv_)
        fading = lum[-1] < 20 and t0 + 2 > dur - 1.3  # intentional fade-out to black at the end
        if (v < a.static_thresh or cv_ < a.cover_thresh) and not fading and not any(t0 >= x0 - 0.01 and t0 + 2 <= x1 + 0.01 for x0, x1 in allow): bad_static.append(f"{t0:.0f}-{t0 + 2:.0f}s(motion {v:.2f}, coverage {cv_:.0%})")
    if bad_static: fails.append("static stretches (looks like a photo, not video): " + ", ".join(bad_static[:8]) + " -> add camera move / parallax / living-still layers")
    info.append("motion profile (2 s windows): " + " ".join(f"{v:.2f}" for _, v in prof)); info.append("moving-area coverage: " + " ".join(f"{c:.0%}" for c in cprof))
    jolts = [times[i] for i in range(2, len(mags) - 1) if not np.isnan(mags[i]) and mags[i] > 2.0 * np.nanmedian(mags[max(0, i - 6):i + 6]) and mags[i] > 0.6]
    jumps = [times[i] for i, m in enumerate(mags) if not np.isnan(m) and m > max(8.0, mean_m * 6)]
    if jumps: warns.append("motion spikes at " + ", ".join(f"{t:.1f}s" for t in jumps[:8]) + " (ok if transition/impact/source dolly; else jitter)")
    if int(np.sum(lum < 8)) > 2: fails.append("near-black frames")
    dr = np.abs(np.diff(np.array(rgb), axis=0)).max(axis=1) if len(rgb) > 1 else np.array([0.0])
    if int(np.sum(dr > 60)) > max(2, len(cuts)): warns.append("abrupt colour jumps beyond cuts (grade inconsistency?)")

    # flash events (luma jumps) for sync check
    dl = np.diff(lum, prepend=lum[0]); flashes = [times[i] for i in range(len(lum)) if dl[i] > 6 and lum[i] > np.median(lum) and lum[min(i + 3, len(lum) - 1)] < lum[i] - 3]

    # ---------- audio ----------
    ons = []
    if not au: fails.append("no audio stream")
    else:
        lufs, tp, lra = ebur(a.video)
        info.append(f"audio {lufs} LUFS, true peak {tp} dBFS, LRA {lra}")
        if lufs is None or lufs < -40: fails.append(f"audio is silent/dead ({lufs} LUFS) - check ffmpeg -map (Remotion mp4 carries an empty track)")
        else:
            if not (-20 <= lufs <= -11): warns.append(f"loudness {lufs} LUFS outside -20..-11")
            if tp is not None and tp > -1.0: fails.append(f"true peak {tp} dBFS > -1")
            x, sr = decode_audio(a.video); n = sr; nwin = len(x) // n
            flat_bad, hf_bad = [], []
            e_db = []
            for k in range(nwin):
                seg = x[k * n:(k + 1) * n] * np.hanning(n)
                P = np.abs(np.fft.rfft(seg)) ** 2 + 1e-12; fq = np.fft.rfftfreq(n, 1 / sr)
                band = (fq > 60) & (fq < 9000)
                flat = float(np.exp(np.mean(np.log(P[band]))) / np.mean(P[band]))
                hf = float(P[(fq > 2500) & (fq < 9000)].sum() / P.sum())
                e_db.append(10 * np.log10(np.mean(seg ** 2) + 1e-12))
                if flat > 0.06 and e_db[-1] > -45: flat_bad.append(k)
                if hf > 0.45 and e_db[-1] > -38: hf_bad.append(k)
            info.append("audio per-second flatness (noise-like >0.06): " + (",".join(map(str, flat_bad)) or "none") + " | harsh HF>45%: " + (",".join(map(str, hf_bad)) or "none"))
            runs = max([sum(1 for _ in g) for k_, g in __import__("itertools").groupby(np.diff([-9] + flat_bad + [999]) == 1) if k_] + [0]) + 1 if len(flat_bad) > 1 else len(flat_bad)
            if runs >= 3: fails.append(f"audio is noise-like (hiss/white-noise character) at seconds {flat_bad[:10]} - use real licensed samples, not synthesised noise")
            elif flat_bad: warns.append(f"noise-like audio at seconds {flat_bad}")
            if len(hf_bad) >= 2: fails.append(f"harsh high-frequency energy at seconds {hf_bad[:10]} (ear-piercing)")
            Pall = np.abs(np.fft.rfft(x)) ** 2; fall = np.fft.rfftfreq(len(x), 1 / sr); hi3 = float(Pall[fall > 3000].sum() / Pall.sum() * 100)
            info.append(f"audio brightness: {hi3:.3f}% of energy above 3 kHz")
            if hi3 < 0.01: warns.append(f"audio is dull/muffled ({hi3:.4f}% energy > 3 kHz): add brighter layers/definition (metal crack, air, glass), avoid low-only samples")
            # onsets (broadband energy jump) for sync
            env = np.array([np.sqrt(np.mean(x[i:i + sr // 20] ** 2)) for i in range(0, len(x) - sr // 20, sr // 20)])
            ed = 20 * np.log10(env + 1e-6)
            for i in range(2, len(ed)):
                if ed[i] - np.median(ed[max(0, i - 10):i]) > 6: ons.append(i * 0.05)
            # hero moments: sub-bass hit + visual flash/jolt
            lo = np.array([np.sqrt(np.mean(np.convolve(x[i:i + sr // 20], np.ones(40) / 40, "same") ** 2)) for i in range(0, len(x) - sr // 20, sr // 20)])
            lo_db = 20 * np.log10(lo + 1e-6)
            for t in a.hero:
                i0, i1 = int((t - 0.4) / 0.05), int((t + 0.8) / 0.05)
                base = np.median(lo_db[max(0, int((t - 3) / 0.05)):int((t - 0.5) / 0.05)] if t > 3.5 else lo_db)
                if lo_db[i0:i1].max() - base < 8: fails.append(f"hero moment {t:.2f}s has no real sub-bass hit (+{lo_db[i0:i1].max() - base:.1f} dB, need >= +8)")
                kk = int(0.005 * sr); e5 = np.array([np.abs(x[j:j + kk]).max() for j in range(0, len(x) - kk, kk)]); e5db = 20 * np.log10(e5 + 1e-6)
                w0, w1 = int(max(0, t - 0.6) / 0.005), int((t + 1.5) / 0.005)
                on = (w0 + int(np.argmax(e5db[w0:w1] >= e5db[w0:w1].max() - 14))) * 0.005
                info.append(f"hero {t:.2f}s: audio transient onset at {on:.3f}s (offset {on - t:+.3f}s)")
                if on - t > 0.10 or on - t < -0.25: fails.append(f"hero moment {t:.2f}s: audio transient onset is {on - t:+.2f}s off (need -0.25..+0.10; align the sample's ONSET to the measured visual event)")
                if not any(abs(f_ - t) <= 0.25 for f_ in flashes) and not any(abs(j_ - t) <= 0.35 for j_ in jolts): warns.append(f"hero moment {t:.2f}s: no visible flash/jolt within 0.25 s (audio-visual sync unproven)")
    for f_ in flashes:
        if au and not any(0 <= o - f_ <= 2.5 for o in ons) and not any(-0.4 <= f_ - t <= 1.6 for t in a.hero):
            warns.append(f"visual flash at {f_:.1f}s has no sound within 2.5 s (lightning/impact without sound?)")

    # ---------- text via OCR ----------
    cap = cv2.VideoCapture(a.video); frames_dir = os.path.join(out, "ocr_frames"); os.makedirs(frames_dir, exist_ok=True)
    paths = []
    for k in range(int(dur / 0.75) + 1):
        t = k * 0.75
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000); ok, f = cap.read()
        if ok:
            p = os.path.join(frames_dir, f"t{t:06.2f}.png"); cv2.imwrite(p, f); paths.append(p)
    cap.release()
    ocr = {}
    ocr_backend = "none"
    if a.no_ocr: pass
    elif os.name == "nt":
        ocr_backend = "windows"
        # chunks of 60: on long videos all paths don't fit one command line (WinError 206)
        for c0 in range(0, len(paths), 60):
            r = subprocess.run(["powershell", "-NoProfile", "-File", os.path.join(HERE, "ocr_frames.ps1"), "-Images", ",".join(paths[c0:c0 + 60])], capture_output=True, text=True, encoding="utf-8", errors="replace")
            for line in r.stdout.splitlines():
                if "\t" in line:
                    pth, txt = line.split("\t", 1); ocr[pth] = txt
    elif shutil.which("tesseract"):
        ocr_backend = "tesseract"
        for pth in paths:
            r = run(["tesseract", pth, "stdout", "-l", a.ocr_lang]); ocr[pth] = " | ".join(l for l in r.stdout.splitlines() if l.strip())
    if ocr_backend == "none" and not a.no_ocr: warns.append("no OCR backend (Windows OCR or tesseract) - on-screen text checks skipped")
    info.append(f"OCR backend: {ocr_backend}")
    alltxt = " ".join(ocr.values())
    json.dump({os.path.basename(k): v for k, v in ocr.items()}, open(os.path.join(out, "ocr.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if any("ERROR" in v for v in ocr.values()): warns.append("OCR errored on some frames")
    if MOJI.search(alltxt): fails.append("mojibake in on-screen text: " + MOJI.search(alltxt).group(0))
    if a.texts:
        up = lambda s_: re.sub(r"[^\w]", "", s_.translate(TR_UP).upper())
        ascii_ = lambda s_: s_.translate(str.maketrans("ÇĞİÖŞÜ", "CGIOSU"))
        hay = up(alltxt); hay_ascii = ascii_(hay)
        for line in open(a.texts, encoding="utf-8").read().splitlines():
            for word in line.split():
                wu = up(word)
                if len(wu) < 4 or wu in hay or contains_fuzzy(hay, wu): continue
                wa = ascii_(wu)
                if wa != wu and (wa in hay_ascii) and wu not in hay: fails.append(f"diacritics lost on screen: expected '{word}' but OCR sees the ASCII/garbled form")
                else: warns.append(f"OCR could not read '{word}' (small/fading/letter-spaced?) - verify in text frames by eye: {frames_dir}")
    info.append(f"OCR read {sum(1 for v in ocr.values() if v.strip())}/{len(paths)} sampled frames with text")

    # ---------- sheets ----------
    cap = cv2.VideoCapture(a.video); th = []
    for i in range(a.frames):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int((i + .5) * total / a.frames)); ok, f = cap.read()
        if ok:
            t = Image.fromarray(cv2.cvtColor(cv2.resize(f, (480, int(480 * h / w))), cv2.COLOR_BGR2RGB))
            ImageDraw.Draw(t).text((6, 4), f"{(i + .5) * dur / a.frames:.1f}s", fill=(255, 255, 0)); th.append(t)
    cap.release()
    if th:
        c = 4; rws = (len(th) + c - 1) // c; tw, thh = th[0].size
        sh = Image.new("RGB", (c * tw, rws * thh))
        for i, t in enumerate(th): sh.paste(t, ((i % c) * tw, (i // c) * thh))
        sh.save(os.path.join(out, "contact_sheet.jpg"), quality=88)

    md = [f"# QC {os.path.basename(a.video)}  (sha {sha})", ""] + [f"- {x}" for x in info] + [""]
    md += [f"**FAIL** {x}" for x in fails] + [f"WARN {x}" for x in warns]
    if not fails and not warns: md.append("PASS - no findings")
    md += ["", "## Agent must still do before delivering (cannot be measured)",
           "- [ ] opened contact_sheet.jpg of THIS file and checked story/light/physics by eye",
           "- [ ] every overlay/graphic is anchored to something in the shot (no floating blips/markers)",
           "- [ ] every AI still audited for gibberish text / extra limbs / wrong logos",
           "- [ ] this is the ONLY version being delivered (drafts stay in the work folder)"]
    open(os.path.join(out, "qc_report.md"), "w", encoding="utf-8").write("\n".join(md))
    json.dump({"video": a.video, "sha": sha, "fails": fails, "warns": warns, "info": info}, open(os.path.join(out, "qc_report.json"), "w"), indent=1)
    print("\n".join(md)); print(f"\nOutput: {out}")
    sys.exit(1 if fails else 0)

if __name__ == "__main__":
    main()
