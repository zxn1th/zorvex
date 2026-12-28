# Train and check a Zorvex wake word

The project looks for `models/zorvex.onnx` and calls that phrase **Zorvex**.
Without a custom model, the existing wake setup uses **Hey Jarvis** when the
fallback model is installed. Wake detection controls listening. Owner authority
still comes from the authenticated session.

## Prepare a separate training workspace

Use a separate Linux x86-64 training environment with CPython 3.11, an eSpeak NG
runtime, and room for the feature datasets. Upstream training was designed for
Linux. The Mac runs ONNX inference. Keep training files outside the Zorvex checkout.
The source revisions and CLI below were checked against upstream. Installing the
training environment, generating speech, and training a model remain pending an
owner run. [Upstream training guide](https://github.com/dscripka/openWakeWord/tree/368c03716d1e92591906a84949bc477f3a834455#training-new-models)

```sh
git clone https://github.com/dscripka/openWakeWord.git
git -C openWakeWord checkout --detach 368c03716d1e92591906a84949bc477f3a834455
git clone https://github.com/dscripka/piper-sample-generator.git
git -C piper-sample-generator checkout --detach f1988a4d54eddb23d99e86f0adfef6226a85acc7
python3.11 -m venv wake-train-env
wake-train-env/bin/python -m pip install -e ./openWakeWord
wake-train-env/bin/python -m pip install 'numpy<2' 'torch==2.5.1' 'torchaudio==2.5.1' \
  'torchinfo<2' 'torchmetrics<1' 'speechbrain==0.5.16' 'huggingface_hub<1' \
  'audiomentations<1' 'torch-audiomentations<1' 'PyYAML<7' 'onnx<2' \
  'pronouncing<1' 'mutagen<2' 'acoustics<1' 'deep-phonemizer==0.0.19' \
  espeak-phonemizer webrtcvad
```

The package list targets the ONNX trainer and excludes TensorFlow conversion.
Check `wake-train-env/bin/python openWakeWord/openwakeword/train.py --help`
after installing and record the resolved package versions with
`wake-train-env/bin/python -m pip freeze`. The pinned trainer accepts
`--training_config`, `--generate_clips`, `--augment_clips`, and `--train_model`.
[Pinned trainer](https://github.com/dscripka/openWakeWord/blob/368c03716d1e92591906a84949bc477f3a834455/openwakeword/train.py)
· [Pinned Piper generator](https://github.com/dscripka/piper-sample-generator/tree/f1988a4d54eddb23d99e86f0adfef6226a85acc7)

Prepare these local inputs in the separate training workspace.

- Place the official `en-us-libritts-high.pt` release checkpoint in
  `piper-sample-generator/models/` next to its checked-in `.pt.json`. The
  generator reads the older PyTorch checkpoint format. Use the trusted release
  asset. [Piper checkpoint release](https://github.com/rhasspy/piper-sample-generator/releases/tag/v1.0.0)
- Use the upstream audio-model setup for the training checkout's mel and
  embedding assets. Supply local folders of room impulse response and
  background recordings you have permission to use. Keep recordings for
  acceptance separate from all training and validation inputs.
  [openWakeWord training assets and setup](https://github.com/dscripka/openWakeWord/blob/368c03716d1e92591906a84949bc477f3a834455/notebooks/automatic_model_training.ipynb)
- Provide a negative training feature array and a distinct false-positive
  validation feature array. The upstream feature bundle includes
  `openwakeword_features_ACAV100M_2000_hrs_16bit.npy` (about 17 GB) and
  `validation_set_features.npy`. Review the dataset terms before obtaining or
  distributing dependent artifacts. The upstream validation calculation
  assumes its reference validation set duration.
  [Feature dataset and license](https://huggingface.co/datasets/davidscripka/openwakeword_features)

openWakeWord code is Apache-2.0, the Piper sample generator code is MIT, and
the upstream pretrained wake classifiers and reference feature dataset list
CC BY-NC-SA 4.0. Check the separate terms and provenance of the checkpoint,
recordings, and every feature input before distributing trained weights.
[openWakeWord license notes](https://github.com/dscripka/openWakeWord/blob/368c03716d1e92591906a84949bc477f3a834455/README.md#license)
· [Piper generator license](https://github.com/dscripka/piper-sample-generator/blob/f1988a4d54eddb23d99e86f0adfef6226a85acc7/LICENSE.md)

## Generate the config and run training

From the training workspace, replace `/path/to/Zorvex` and the input paths
in this command. It writes a new training config and prints the exact command
for the pinned trainer. Run the printed command when the inputs and environment
are ready.

```sh
wake-train-env/bin/python /path/to/Zorvex/scripts/prepare_wake_training.py \
  --openwakeword ./openWakeWord --piper ./piper-sample-generator \
  --rir ./rir --background ./background \
  --validation-features ./validation_set_features.npy \
  --negative-features ./openwakeword_features_ACAV100M_2000_hrs_16bit.npy \
  --output ./zorvex-training
```

The ONNX output is `zorvex-training/zorvex.onnx`. Keep the two revisions, config,
resolved package versions, and checksums of the inputs with experimental results.
The upstream augmentation and training contain randomness, so repeated weights
can differ.

## Check and place the model on the Mac

Use the app's existing wake-word setup to fetch its shared inference assets
when you decide to use wake detection. Next, from the Zorvex checkout, give the
checker the trained ONNX and held-out 16 kHz mono PCM16 WAV clips. Include
recordings of the wake word, similar words, normal conversation, and background
noise. Use clips you have permission to evaluate.

```sh
.venv/bin/python scripts/check_wake_model.py \
  --model /path/to/zorvex-training/zorvex.onnx \
  --positive /path/to/holdout/zorvex-1.wav /path/to/holdout/zorvex-2.wav \
  --negative /path/to/holdout/vortex.wav /path/to/holdout/room.wav \
  --threshold 0.5
```

The JSON reports maximum score and decision for each clip, and false accepts
and misses across the labeled clips. Those percentages describe this input set.
Room-wide false accepts per hour require a separate long-running acceptance
test. The checker uses local inference assets and resets prediction state
between clips. It warms each reset with 400 ms of silence before collecting
scores and zero-pads the final partial 80 ms frame.

If the held-out results justify a live trial, place the verified ONNX in
`models/zorvex.onnx` and restart Zorvex. Confirm the Wake Word panel displays
**Zorvex**. Keep trained weights out of version control. The existing loader
handles custom and fallback models.
