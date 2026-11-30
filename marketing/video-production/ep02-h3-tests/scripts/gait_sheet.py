"""Walking-motion review: gait strips against the Episode 1 walk, plus edit-speed copies.

python3 gait_sheet.py OUT.jpg TAKE [TAKE ...]
Row 1 is Episode 1's approved walk (goji-reel-animation-v8/clips/01-swagger.mp4); each further
row is a take. Every row shows frames 24-60, every third frame (1.0-2.5 s of steady walking).
Also writes <take>/<take>-x1.15.mp4: the take sped up 1.15x at 30 fps, the way the Episode 1
edit retimed its walk (1.09x) and entry (1.22x). Footage stays outside the repository.
"""
import subprocess, sys
from pathlib import Path

PRIV = Path('/Users/tidepool/Projects/goji-ep02-runtime/takes')
EP1 = Path('/Users/tidepool/Projects/goji-reel-animation-v8/clips/01-swagger.mp4')
out = Path(sys.argv[1])
rows = [EP1] + [PRIV / t / f'{t}.mp4' for t in sys.argv[2:]]
tmp = []
for i, src in enumerate(rows):
    row = out.parent / f'_row{i}.jpg'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', str(src), '-vf',
                    'select=between(n\\,24\\,60)*not(mod(n-24\\,3)),scale=144:256,tile=13x1',
                    '-frames:v', '1', '-fps_mode', 'passthrough', str(row)], check=True)
    tmp.append(row)
    if src != EP1:
        fast = src.parent / f'{src.stem}-x1.15.mp4'
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', str(src), '-vf', 'setpts=PTS/1.15,fps=30',
                        '-an', '-c:v', 'libx264', '-crf', '18', '-pix_fmt', 'yuv420p', str(fast)], check=True)
inputs = sum([['-i', str(r)] for r in tmp], [])
subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', *inputs, '-filter_complex',
                ''.join(f'[{k}]' for k in range(len(tmp))) + f'vstack=inputs={len(tmp)}', str(out)], check=True)
for r in tmp:
    r.unlink()
print(out)
