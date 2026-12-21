# Arivien live screen (Windows PC, no Docker)

Watches webcams and CCTV (RTSP) cameras, recognises people, animals, vehicles
and objects, and raises restricted-area alerts through the Arivien engine.
Everything runs on this computer. Screen: http://localhost:8090

| Part | Used for |
|---|---|
| RF-DETR medium | Live detection (80 kinds of things) |
| CLIP ViT-B/16 | Search in plain words, bird types, things you teach it |
| MiniCPM-V 4.7 1B | Alert descriptions and questions about a picture |
| Arivien engine | Alert rules, tower light, alert log |

Alerts depend only on RF-DETR and fixed rules, never on MiniCPM-V.

## Setup

Needs Windows with WSL Ubuntu (and `gcc`), Python 3.13, about 3 GB of disk and
a graphics card with 4 GB of memory. Run these in Git Bash.

**1. Engine and message broker, inside WSL Ubuntu:**

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
mkdir -p ~/arivien-run/debs ~/arivien-run/broker && cd ~/arivien-run/debs
apt-get download $(apt-get install -s --no-install-recommends mosquitto | awk '/^Inst/{print $2}')
for d in *.deb; do dpkg -x "$d" ../broker; done
```

**2. Python packages, from the root of this repo:**

```bash
H=~/arivien-webcam; mkdir -p $H/models/clip $H/models/minicpm $H/runner
python -m venv $H/venv2 && $H/venv2/Scripts/python -m pip install -r local/vision/requirements.txt
```

**3. Models and the MiniCPM-V runner (about 2.2 GB):**

```bash
HF=https://huggingface.co; cd $H
curl -fL -o models/rfdetr_m.onnx $HF/onnx-community/rfdetr_medium-ONNX/resolve/main/onnx/model.onnx
curl -fL -o models/clip/vision.onnx $HF/Xenova/clip-vit-base-patch16/resolve/main/onnx/vision_model_fp16.onnx
curl -fL -o models/clip/text.onnx $HF/Xenova/clip-vit-base-patch16/resolve/main/onnx/text_model_fp16.onnx
curl -fL -o models/clip/tokenizer.json $HF/Xenova/clip-vit-base-patch16/resolve/main/tokenizer.json
curl -fL -o models/minicpm/model.gguf $HF/openbmb/MiniCPM-V-4.7-1B-gguf/resolve/main/MiniCPM-V-4_7-1B-Q4_K_M.gguf
curl -fL -o models/minicpm/eyes.gguf $HF/openbmb/MiniCPM-V-4.7-1B-gguf/resolve/main/mmproj-model-f16.gguf
curl -fL -o runner/r.zip https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-win-vulkan-x64.zip
sha256sum -c <<'SUMS' && python -m zipfile -e runner/r.zip runner/bin && rm runner/r.zip
768928acf337ac86d069c9d55a929e11e563c1e1d272a3ffc9366248d66b2654 *models/rfdetr_m.onnx
3e261924f7d66d04f10bb131f7f212162d9ee82199544771aa2dd318bb7e2b7b *models/clip/vision.onnx
9e423931894ecbfc018894006883082edf010fce63f9cba02ffb6659582d8101 *models/clip/text.onnx
f18f594747e5317ab490cff9c06339c9cfb89acbe2f02ebc48a4e167bc23576d *models/minicpm/model.gguf
fb9cc047a3cdad5317fd8433a4aeda2d22f00f02ca4bd93b34ad84165b25a900 *models/minicpm/eyes.gguf
77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07 *runner/r.zip
SUMS
```

## Run

In VS Code press **Ctrl+Shift+B**, or use two terminals from the repo root:

```bash
wsl.exe -d Ubuntu -- bash local/run-demo.sh vision
~/arivien-webcam/venv2/Scripts/python local/vision/app.py
```

## Known limits

- Not yet tested with a real CCTV camera.
- MiniCPM-V can be wrong or make things up. Do not use it for safety decisions.
- Taught names work best for dogs, birds and objects. Different cats look very
  alike to the model. Teaching specific people is deliberately not supported.
- No helmet or vest alerts. Those need a specially trained model.
- Two models must never use the graphics card at once from the same program
  (DirectML crashes the NVIDIA driver); `detector.GPU` guards this.

## Privacy

Alert pictures (latest 300) and sightings of people, animals and vehicles
(latest 3,000) are saved in `~/arivien-webcam`. Camera addresses, **including
CCTV passwords, are stored there unencrypted** in `cameras.json`. The screen only
opens on the computer it runs on. Check local rules before filming people.

## Accuracy tests

`evaluate.py` and `evaluate_brain.py` score the models on COCO val2017 photos.
They need `instances_val2017.json` in `~/arivien-webcam/eval/annotations`; run
`evaluate.py` first, as it downloads the photos.
