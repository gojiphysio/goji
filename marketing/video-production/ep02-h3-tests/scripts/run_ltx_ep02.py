"""W3: the Episode 1 LTX 2.5 walk recipe on the T01 action (walking-motion test, 30 Nov 2026).

Usage: python3 run_ltx_ep02.py t01-W3-s1017 [...]
Same runtime, adapter, model, resolution, steps and image anchor as goji-reel-animation-v8
jobs.json shot 01-swagger (LTX-2.5 distilled Q8 on MLX, 576x1024, 24 fps, Episode 1 street
still at frame 0, strength 1.0). Only the prompt adds the T01 events, and the length is
193 frames (8 s on LTX's 8k+1 grid). Stop ComfyUI first: both models do not fit together.
Footage stays outside the repository, as for the H3 takes.
"""
import hashlib, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path('/Users/tidepool/Projects/goji-ep02-runtime/takes')
PYTHON = '/Users/tidepool/Projects/goji-video-engine/.venv/bin/python'
ADAPTER = Path('/Users/tidepool/Projects/goji-reel-animation-v8/scripts/ltx25_community_adapter.py')
MODEL = Path('/Users/tidepool/Models/ltx-2.5-mlx-q8')
STILL = ROOT.parents[0] / 'skills/goji-gta-video/assets/ep01-street.png'
PROMPTS = json.loads((ROOT / 'prompts/ep02-prompts.json').read_text())


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


for take in sys.argv[1:]:
    scene, variant, seed = take.split('-')
    seed = int(seed[1:])
    prompt = PROMPTS[f'{scene}/{variant}']
    priv = PRIVATE / take
    priv.mkdir(parents=True, exist_ok=True)
    out = priv / f'{take}.mp4'
    cmd = [PYTHON, str(ADAPTER), 'generate', '--model', str(MODEL), '--distilled', '--prompt', prompt,
           '--width', '576', '--height', '1024', '--frames', '193', '--frame-rate', '24', '--seed', str(seed),
           '--no-audio', '--output', str(out), '--image', str(STILL), '0', '1.0']
    rec = {'take': take, 'status': 'running',
           'settings': dict(scene=scene, variant=variant, seed=seed, width=576, height=1024, frames=193, steps='8+3 distilled',
                            lora='none (LTX-2.5 distilled Q8, MLX)', prompt_key=f'{scene}/{variant}',
                            prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                            prompt_format='LTX prose (Episode 1 01-swagger recipe plus T01 events)'),
           'inputs': [{'role': 'first-frame image, strength 1.0', 'path': str(STILL.relative_to(ROOT.parents[2])), 'sha256': sha(STILL)}],
           'runtime': {'engine': 'dgrauet/ltx-2-mlx 0.18.0 (goji-video-engine venv)', 'adapter_sha256': sha(ADAPTER),
                       'model': str(MODEL), 'env': 'LTX2_COMPUTE_DTYPE=float16', 'hardware': 'Mac M5 Pro, 64 GB'},
           'command': cmd, 'private_dir': str(priv)}
    (ROOT / 'takes' / f'{take}.json').write_text(json.dumps(rec, indent=1))
    print(time.strftime('%H:%M:%S'), 'start', take, flush=True)
    t0 = time.time()
    with (priv / 'ltx.log').open('w') as log:
        r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT,
                           env=dict(os.environ, PYTHONUNBUFFERED='1', LTX2_COMPUTE_DTYPE='float16'))
    rec['wall_seconds'] = round(time.time() - t0, 1)
    if r.returncode or not out.exists():
        rec['status'] = 'failed'
    else:
        probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0',
                                                    '-show_entries', 'stream=width,height,nb_read_frames,r_frame_rate',
                                                    '-of', 'json', str(out)]))['streams'][0]
        nfr = int(probe['nb_read_frames'])
        idx = [round(i * (nfr - 1) / 11) for i in range(12)]
        sel = '+'.join(f'eq(n\\,{i})' for i in idx)
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', str(out), '-vf', f"select='{sel}',scale=288:-2,tile=6x2",
                        '-frames:v', '1', '-fps_mode', 'passthrough', str(priv / 'contact.jpg')], check=True)
        rec.update(status='generated', output={'path': str(out), 'sha256': sha(out), 'probe': probe}, contact_frames=idx)
    (ROOT / 'takes' / f'{take}.json').write_text(json.dumps(rec, indent=1))
    (priv / 'run.json').write_text(json.dumps(rec, indent=1))
    print(time.strftime('%H:%M:%S'), take, rec['status'], rec['wall_seconds'], flush=True)
