import json, os, subprocess, sys, shutil, pytest

HERE = os.path.dirname(__file__)

def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)

@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_static_and_silent_video_fails(tmp_path):
    v = str(tmp_path / "still.mp4")
    ff("-f", "lavfi", "-i", "color=c=gray:s=1920x1080:d=4", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
       "-t", "4", "-pix_fmt", "yuv420p", "-shortest", v)
    r = subprocess.run([sys.executable, "-m", "video_qc_gate", v, "--no-ocr"], capture_output=True, text=True)
    assert r.returncode == 1
    rep = json.load(open(os.path.join(str(tmp_path), "still_qc", "qc_report.json")))
    assert any("static" in f for f in rep["fails"])
    assert any("silent" in f for f in rep["fails"])

@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_moving_video_passes_motion(tmp_path):
    v = str(tmp_path / "moving.mp4")
    ff("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=4,scroll=h=0.004:v=0.003", "-f", "lavfi", "-i", "sine=f=440:d=4",
       "-pix_fmt", "yuv420p", "-af", "volume=-14dB", "-shortest", v)
    subprocess.run([sys.executable, "-m", "video_qc_gate", v, "--no-ocr"], capture_output=True, text=True)
    rep = json.load(open(os.path.join(str(tmp_path), "moving_qc", "qc_report.json")))
    assert not any("static" in f for f in rep["fails"])
    assert not any("silent" in f for f in rep["fails"])
