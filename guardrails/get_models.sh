#!/bin/bash
# Downloads the attack detector (Apache 2.0) at a fixed version and checks it.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p models/attack-detector && cd models/attack-detector
base=https://huggingface.co/Horizon-Labs/prompt-injection-guard-small/resolve/e06f9626dc214338093993e1ac7a6bc687b1a555
curl -fL --no-progress-meter -O "$base/onnx/model_quantized.onnx" -O "$base/tokenizer.json" -O "$base/LICENSE" -O "$base/NOTICE"
sha256sum -c <<'SUMS'
5e4511b71f5010358ea714c3dd829187f3c11f3dbbf7f59bf5746b74ed804ef7  model_quantized.onnx
d7b0f29200689f4cfd05500ca27aefde6b640efed487b8d9f8f7005beeac61b1  tokenizer.json
SUMS
