#!/usr/bin/env python3
"""Build a Kokoro voice-sample audiobook: one chapter per English voice, same passage.

ebook2audiobook's UI can't choose a Kokoro voice (English is hardcoded to af_heart in
lib/conf_models.py; its voice dropdown is for cloning/voice conversion instead), so this
drives e2a's own bundled audio.cpp server directly. Run INSIDE the e2a container:

  docker compose run --rm -T --entrypoint python ebook2audiobook \
      /scripts/kokoro_voice_samples.py /app/audiobooks/voice-samples.m4b ["passage text"]

(the stack mounts this scripts/ folder at /scripts). Stdlib + the image's ffmpeg only.
"""
import glob
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

VOICES = {  # English voices in the Kokoro-82M GGUF (model_specs/kokoro_tts.json)
    'af_heart': 'US female', 'af_alloy': 'US female', 'af_aoede': 'US female', 'af_bella': 'US female',
    'af_jessica': 'US female', 'af_kore': 'US female', 'af_nicole': 'US female', 'af_nova': 'US female',
    'af_river': 'US female', 'af_sarah': 'US female', 'af_sky': 'US female',
    'am_adam': 'US male', 'am_echo': 'US male', 'am_eric': 'US male', 'am_fenrir': 'US male',
    'am_liam': 'US male', 'am_michael': 'US male', 'am_onyx': 'US male', 'am_puck': 'US male', 'am_santa': 'US male',
    'bf_alice': 'UK female', 'bf_emma': 'UK female', 'bf_isabella': 'UK female', 'bf_lily': 'UK female',
    'bm_daniel': 'UK male', 'bm_fable': 'UK male', 'bm_george': 'UK male', 'bm_lewis': 'UK male',
}
PASSAGE = ("Our ideas about sex are so complicated that we make the activity complicated. "
           "I'm here to make both your ideas and your sexual activity less complicated. "
           "In my thirty-plus years as a sex therapist and marriage counselor, this almost always "
           "makes sex easier and more enjoyable. In many cases, more frequent, too.")


def main():
    out = sys.argv[1]
    text = sys.argv[2] if len(sys.argv) > 2 else PASSAGE
    pkg = glob.glob('/app/lib/classes/tts_engines/venvs/audiocpp/linux-x64-cuda*/audiocpp-server-*')[0]
    model = glob.glob('/app/models/tts/audiocpp/**/kokoro-82m-q8_0.gguf', recursive=True)[0]
    env = dict(os.environ)
    if os.path.isfile(env.get('PHONEMIZER_ESPEAK_LIBRARY', '')):
        env['AUDIOCPP_ESPEAK_LIBRARY'] = env['PHONEMIZER_ESPEAK_LIBRARY']
    if os.path.isfile(os.path.join(env.get('ESPEAK_DATA_PATH', ''), 'phontab')):
        env['AUDIOCPP_ESPEAK_DATA'] = env['ESPEAK_DATA_PATH']
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); port = s.getsockname()[1]
    srv = subprocess.Popen([os.path.join(pkg, 'audiocpp_server'), '--model', model, '--family', 'kokoro_tts',
                            '--model-id', 'kokoro', '--backend', 'cuda', '--host', '127.0.0.1', '--port', str(port),
                            '--no-ui'], cwd=pkg, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f'http://127.0.0.1:{port}'
    work = tempfile.mkdtemp()
    try:
        for _ in range(120):
            try:
                urllib.request.urlopen(base + '/health', timeout=2); break
            except urllib.error.HTTPError:
                break  # server answers (no /health route): it is up
            except Exception:
                if srv.poll() is not None:
                    sys.exit('server died: ' + srv.stderr.read().decode()[-2000:])
                time.sleep(1)
        files, chapters, t = [], [], 0.0
        for i, (vid, desc) in enumerate(VOICES.items()):
            body = {'model': 'kokoro', 'input': f'This is {vid.split("_")[1].capitalize()}. ' + text,
                    'response_format': 'wav', 'language': 'en-gb' if vid[0] == 'b' else 'en-us',
                    'options': {'voice_id': vid, 'seed': 1}}
            req = urllib.request.Request(base + '/v1/audio/speech', json.dumps(body).encode(),
                                         {'Content-Type': 'application/json'})
            wav = os.path.join(work, f'{i:02}.wav')
            open(wav, 'wb').write(urllib.request.urlopen(req, timeout=300).read())
            dur = float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                                 '-of', 'csv=p=0', wav]).decode()) + 1.0  # +1 s gap below
            files.append(wav); chapters.append((t, t + dur, f'{i + 1:02}. {vid} ({desc})')); t += dur
            print(f'{vid:12} {dur:5.1f}s', flush=True)
        lst = os.path.join(work, 'list.txt')
        open(lst, 'w').write(''.join(f"file '{f}'\nfile '{work}/gap.wav'\n" for f in files))
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=24000:cl=mono', '-t', '1',
                        f'{work}/gap.wav'], check=True)
        meta = os.path.join(work, 'meta.txt')
        open(meta, 'w').write(';FFMETADATA1\ntitle=Kokoro Voice Samples\nartist=TTS Test\nalbum=Kokoro Voice Samples\n' +
                              ''.join(f'[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(a * 1000)}\nEND={int(b * 1000)}\ntitle={n}\n'
                                      for a, b, n in chapters))
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lst, '-i', meta,
                        '-map', '0:a', '-map_metadata', '1', '-map_chapters', '1', '-c:a', 'aac', '-b:a', '96k',
                        '-ar', '24000', '-ac', '1', out], check=True)
        print('wrote', out)
    finally:
        srv.terminate()


if __name__ == '__main__':
    main()
