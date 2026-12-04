# Media workers and editorial exchange

## Local assembly

Install FFmpeg and FFprobe with the `libx264` and `prores_ks` encoders. The standard Python environment provides Pillow, OpenTimelineIO, and eSpeak NG through `espeakng-loader`. A system `espeak-ng` executable takes precedence. Record the exact FFmpeg build and eSpeak NG notices when redistributing worker images. The H.264 encoder used here, `libx264`, affects FFmpeg’s build license, and eSpeak NG is GPL-3.0-or-later. [FFmpeg licensing](https://ffmpeg.org/legal.html) · [eSpeak NG license](https://github.com/espeak-ng/espeak-ng#license-information) Rendering and guide narration work without a provider account or an inference checkpoint.

A preview defaults to 640 × 360 or 360 × 640. In Delivery, 720p and 1080p previews support closer picture review. The resolution describes the export raster. The manifest also records the native source size for each shot. Each shot uses its selected video, selected still, approved reference keyframe, or an illustrated storyboard. The fictional Forma template has its own bottle illustration. Frames without selected media carry a storyboard label. Preview narration uses the selected language and eSpeak NG when a recording is absent. The manifest identifies scratch narration and any speed adjustment made to fit the approved time.

Masters require selected, approved visual assets. A shot can select a dedicated portrait or landscape picture through `aspect_assets`. Each format uses its own selection when present and the shared take otherwise. Each narrated shot needs a selected recording for that language or a voice track clip covering the shot. A silent shot needs only picture. Selected video takes retain their native sound on the effects stem by default. The renderer holds the last video frame if the take is shorter than the approved cut. Select `left`, `right`, `top`, `bottom`, `center`, or `fit` as the aspect-specific composition to control framing. Other director notes are retained with center framing.

Social masters use 1920 × 1080 or 1080 × 1920 H.264/AAC. The TV review profile produces a ProRes 422 HQ / stereo 48 kHz 24-bit PCM `.mov` by default. SDR delivery uses BT.709, with source color assumptions recorded per shot. Supply an SDR trim for HDR footage. The clean profile omits titles, graphic marks, and burned captions. Every cut includes SRT and WebVTT captions, 48 kHz 32-bit float voice, music and effects WAV stems, a poster, and a JSON manifest. The manifest records source pixel sizes, delivery stream details, finished duration, measured integrated loudness and true peak, and file digests. Silent audio has `-inf` integrated loudness. An outlet's current file specification, disclosure and human approval determine whether the review master can be delivered.

## Select and clear pictures by frame

In **Storyboard**, choose a shot and a frame. **Selected visual** assigns the shared picture. **Picture override** assigns a different source to that frame. Choose **Use shared selected visual** to remove an override. Save the shot, review each composition and approve the shot. Changing a source reopens the shot and board approvals. A shared video in-point applies to every selected video for the shot. A still plate always starts at its first frame.

**Still camera move** defaults to static. **Push in** moves from 100% to 106% of the chosen composition. **Pull back** reverses the same path. The camera stays centered and removes at most 2.84% from each edge. Allow that margin when framing the product. Copy, captions and logos stay fixed, and a selected video plays its own recorded motion. The manifest records the requested and applied move, zoom endpoints, source ID, aspect, start frame and frame count. OTIO preserves these values as editable clip metadata for a studio round trip. In an external editor, reproduce the two centered scale keyframes if it does not render the studio metadata. [FFmpeg perspective filter](https://ffmpeg.org/ffmpeg-filters.html#perspective)

In **Delivery**, select the frame you reviewed before recording final sign-off. Its QC and master checks follow the selected picture and its provenance, along with shared production inputs. A rights change on a portrait-only picture requires fresh clearance for the portrait cut. A change to a shared input can affect both cuts. Existing projects continue to use the shared picture, and existing whole-project sign-offs cover both frames. Each OTIO timeline can be conformed back against the selected picture for its recorded frame.

## Review and repair a video take

Open a saved shot in **Storyboard → Review and repair video**. Generate a new performance from the shot's direction and visual references, or start from an existing video up to 15 seconds. Describe the action the viewer must be able to follow. For a known error on an existing take, give its category and inclusive, zero-based frame range. A focus region magnifies the working area during visual review.

Each round reviews the decoded take, records findings against frames, generates a candidate from the best measured take and reviews the candidate again. An isolated exposure flash can be replaced using its two neighbors. For performance defects the local motion worker receives the findings and their times. Each generated patch covers one continuous interval, anchored to the immediately adjacent source poses when the worker supports start and end conditioning. Editor-reported defects have priority. If the opening itself is malformed, choose **Corrected opening frame** or send a project image as `corrected_opening_id` to regenerate the whole performance from that pose. A corrected opening starts a new action trajectory and leaves the final pose free. Repair output must preserve the source frame timing and geometry, and carries its existing audio.

**The default stop target is a 50% relative reduction with up to 10 repair attempts after the baseline.** The defect ratio is the number of distinct frames with confirmed findings divided by all displayed frames. A drop from 20% to 10% meets the numerical target. Uncertain frames are reported separately. A candidate must use the same review settings and timeline, and the target requires a fully assessed take with no remaining critical finding. If the reviewer misses an editor-confirmed issue in the original, its disappearance from a later report cannot earn a win. If the target is missed, critical issues remain or editorial verification is outstanding, the starting take stays in the result player. Each attempted take and its measurements remain available in the history. Reports on a specific take follow exact reuploads and related repairs. A report from another performance supplies a review instruction, while frame numbers stay bound to the video on which the editor observed them.

Visual review uses the installed Ollama vision model named by `STUDIO_OLLAMA_VISION_MODEL`, consecutive frame windows, whole-shot context and local image measurements. Motion blending can flag ordinary filmed movement as uncertain. Technical mode also checks for brief regional position jumps, exposure pulses and repeated pictures. Each new out-and-back event blocks retention even if other defects decrease. It can repair an isolated flash with FFmpeg alone. Performance retakes and new take generation require the local video worker. These scores describe the enabled checks. Editorial selection and approval remain separate.

The job API accepts `POST /api/projects/{pid}/shots/{sid}/repair-loop` with the current project version. Poll `GET /api/projects/{pid}/jobs/{jid}` for frame evidence, uncertainty, starting and lowest measured ratios, the output iteration, rejected attempts, playable takes and a JSON report. Use the normal job cancel endpoint to stop further rounds. The worker checkpoints generated takes before review and counts interrupted generations against the cap. A malformed response for part of a shot marks those frames unassessed. If a review fails, **Retry review of saved take** reuses the saved video and its original repair budget.

### Handoff contact review

In visual review, the **Handoff** action review requires evidence of the receiver's grip forming, both people supporting the object through release, and the same receiver carrying it alone. Automatic mode recognizes handoff direction in the shot. Editors can explicitly select the action for other wording or languages. Each take includes the status of all three checks, sampled frames, observations and retake direction. A blocked action can trigger another attempt even when the generic frame checks find zero defects. Its score stays separate from the percentage of defective frames.

Use a genuine filmed control alongside a rejected generation to check whether the reviewer distinguishes the action. The command below runs the production decoder and reviewer with the same direction and region on both takes. Set the same region around the interaction in both videos, or omit it to use the whole picture. The report records both media hashes, the model and the observations. Exit status 1 means the reviewer failed to withhold the negative, recognize the positive, or use comparable settings. Two abstentions therefore fail qualification.

```sh
uv run --env-file .env.local python scripts/qualify_handoff.py \
  --negative data/cup-transfer/wide/finish/qa/repair-loop/2026-12-04-continuity/free-finish-retake.mp4 \
  --positive data/cup-transfer/wide/filmed/morning-coffee-filmed.mp4 \
  --region .22 .30 .76 .83 --output data/handoff-qualification.json
```

### Café handoff regression

In the December 4 review, repair 7 changed seven of its parent’s 85 decoded frames. One alternate performance had supplied pixels at frames 2–3, 23, 44, 64–65 and 79. The cup briefly returned to the barista at 64–65. A stationary wall patch darkened from 197 to 151 on an 8-bit scale at frame 79 and rebounded to 185 at frame 80. The opening still read as four visible digits including the thumb. The archived 79.2% reduction in flagged frames overstated the quality of the repair.

Replaying the new technical checks on the same bytes flagged regional reversals at 23, 44 and 64–65, plus an exposure pulse at 79. The original 85-frame wide shot, the immediate parent and a 124-frame filmed café control produced zero such alerts. These checks cover short changes that reverse. Grip anatomy and support of the cup still need inspection before accepting a generated handoff.

A full-shot test with an edited five-digit opening removed the earlier cup rebound and preserved all 85 presentation timestamps and the original AAC audio. At frames 18–20 the thumb became hard to trace, and at 50–56 the barista released the cup while it appeared to balance on extended fingertips. At 81–84 the render dissolved toward the pinned closing pose. The checker now marks this late loss of contrast for review, including when it never returns before the cut. Review rejected this version and the corrected-opening workflow now uses a single starting reference. A separate interval repair changed only frames 13–26, yet still washed out the end of the patch before the scene snapped back at frame 27. The same contrast measurement can identify this short collapse and recovery within a continuous shot.

### Café qualification

On the 85-frame wide handoff, a controlled test inserted a single full-frame flash at frame 32. One repair reduced the affected count from 1 to 0. Decoded frame hashes matched at every other position, and the original AAC payload was identical. A separate visual trial reproduced the harder failure mode. The reviewer missed the editor's reported contact defect at frames 21–23, and a retake received fewer findings. The loop retained the baseline. The regression suite also covers an actual discarded retake that replaced the café with an unrelated close-up. [Café comparison fixture and reviewer tests](../tests/test_frame_review.py)

## Edit audio ingredients

In Ingredients, open an audio asset’s **Audio excerpt** action to keep a spoken phrase or sound cue. Enter start and end times in seconds. The new 24-bit PCM WAV retains the source sample rate and channels, with up to 10 milliseconds of fade at each boundary. Its record includes the usable duration, source asset ID, source checksum and sample-accurate bounds. Review its permissions before selecting it for a master. The original recording stays available.

When a cut relies on performed action, turn on **Require a full-length video take for every shot**. The worker requires selected video, renders without a freeze extension and checks the encoded picture frames after the source in-point. Review the actual gesture and its sound against the brief.

## Optional model workers

Provision checkpoints separately in operator-controlled directories. Pin the model revision, record its license and dependencies, and set the corresponding `STUDIO_*_REVISION` for provenance. The application uses only local files. The status endpoint `/api/local-models` verifies configuration and a model marker. A successful take from the actual runtime is the operational check.

| Kind | Operator configuration | Runtime |
|---|---|---|
| Image | `STUDIO_FLUX_MODEL_DIR`, `STUDIO_FLUX_PYTHON`, `STUDIO_FLUX_REVISION` | Install PyTorch, Diffusers with `Flux2KleinPipeline`, Transformers, Accelerate, SentencePiece and Pillow in an isolated environment. Use a local FLUX.2-klein-4B Diffusers checkpoint. An optional image reference guides an edit. [FLUX.2 pipeline](https://huggingface.co/docs/diffusers/en/api/pipelines/flux2) |
| Image on Apple Silicon | `STUDIO_FLUX_ENGINE=mlx`, `STUDIO_FLUX_MODEL_DIR`, `STUDIO_FLUX_PYTHON`, `STUDIO_FLUX_REVISION` | Use the MLX saved-weight layout for FLUX.2-klein-4B together with mflux 0.24. The 4-bit bundle contains the denoiser, text encoder, tokenizer and VAE. A local reference selects the image editing pipeline. [MLX model](https://huggingface.co/mlx-community/flux2-klein-4b-4bit) |
| Video | `STUDIO_WAN_MODEL_DIR`, `STUDIO_WAN_REPO`, `STUDIO_WAN_PYTHON`, `STUDIO_WAN_REVISION` | Prepare the official Wan 2.2 checkout, its CUDA runtime and the original Wan2.2-TI2V-5B checkpoint using the upstream instructions. The worker invokes `generate.py` for text-to-video or image-to-video. It generates short takes at 24 fps, rounded to a supported frame count. The selected picture is conformed to the editorial duration during assembly. [Wan 2.2 installation and GPU requirements](https://github.com/Wan-Video/Wan2.2) |
| Voice | `STUDIO_CHATTERBOX_MODEL_DIR`, `STUDIO_CHATTERBOX_PYTHON`, `STUDIO_CHATTERBOX_REVISION` | Install Chatterbox Multilingual and SoundFile in a separate compatible environment. Supply its complete local weights, tokenizer and `conds.pt` for default voice conditioning. A reference recording requires recorded consent and rights in the project before synthesis. [Chatterbox Multilingual](https://github.com/resemble-ai/chatterbox) |

Each `*_PYTHON` takes the executable path for that worker, defaulting to the server interpreter. For a Torch-based FLUX image or Chatterbox voice worker, `STUDIO_FLUX_DEVICE` and `STUDIO_CHATTERBOX_DEVICE` accept `auto`, `cuda`, `mps`, or `cpu`. A failed or absent model produces a failed or unavailable generation result. A successful take becomes a new asset with model, revision label, seed, and content hash for editorial review. Duration limits apply to individual video takes. Compute cost, realistic throughput and image quality depend on the provisioned hardware and checkpoint.

## Portable project bundle

Unzip the bundle and open `project.otio` in an OpenTimelineIO-compatible application. Each enabled language has a landscape and a portrait cut, for example `project.tr.16x9.otio` and `project.tr.9x16.otio`. Both carry the selected picture, native recorded sound, transparent screen-copy graphics in that format and frame metadata. The shorter `project.tr.otio` and `project.en.otio` names open the primary format, which defaults to landscape. Original sources use relative links under `assets/`. Generated storyboard plates, title graphics and guide narration use `editorial/`. `screenplay.fountain`, caption sidecars, the versioned `project.json`, and `checksums.json` accompany the timelines.

The OTIO interchange carries picture edits, copy overlays, guide or selected voices, and time-positioned music and effects. Approved composition notes and linear gain metadata are available to importers. Held final frames and native clip audio appear on the cut. Delivery cropping and loudness mastering use FFmpeg and should be conformed before final export from another editor. The project JSON retains all source settings for round trips through this studio.

## Signing exported video

Set `STUDIO_C2PA_TOOL` to an installed `c2patool` executable and `STUDIO_C2PA_SIGNER` to an operator-controlled subprocess signer command implementing `--signer-info`. The external signer owns the signing key. C2PA Tool 0.29.0 was exercised against an MP4 using a public development certificate. Configure your production signing identity and verifier trust store independently. [Subprocess signer protocol](https://github.com/contentauth/c2patool/blob/main/docs/signing.md)

The embedded claim records the assembly action, project revision and input asset hashes. Public assertions omit scripts, client details and rights records. The worker independently verifies the encoded video hash and claim signature before publishing the deliverable, and the manifest records verification codes and the observed signer trust. With signing unconfigured the manifest records `unsigned`. A configured signer or verification failure stops that render.

### Provision the Apple Silicon image worker

The following operator setup downloads the 4.61 GB MLX checkpoint into a user cache. Its base is `black-forest-labs/FLUX.2-klein-4B`. Set the resulting variables in the environment of the studio worker process. [Checkpoint contents and license](https://huggingface.co/mlx-community/flux2-klein-4b-4bit/tree/860e87183ceb29e39627c0612ebd66d8ea66e68c)

```sh
studio_runtime="$HOME/.cache/advertisement-agency/runtimes/mflux-0.24"
uv venv --python 3.12 "$studio_runtime"
uv pip install --python "$studio_runtime/bin/python" 'mflux==0.24.0'
export STUDIO_FLUX_ENGINE=mlx
export STUDIO_FLUX_PYTHON="$studio_runtime/bin/python"
export STUDIO_FLUX_REVISION=860e87183ceb29e39627c0612ebd66d8ea66e68c
export STUDIO_FLUX_MODEL_DIR="$HOME/.cache/advertisement-agency/models/flux-klein-4b-mlx/$STUDIO_FLUX_REVISION"
"$studio_runtime/bin/hf" download mlx-community/flux2-klein-4b-4bit \
  --revision "$STUDIO_FLUX_REVISION" --local-dir "$STUDIO_FLUX_MODEL_DIR" \
  --exclude '.DS_Store' '.gitattributes'
```

### Provision Turkish and English speech

The Chatterbox runtime uses its bundled default speaker when a shot has no consented voice reference. On Apple Silicon use a separate Python 3.11 environment. The Perth watermark package in this version requires the legacy `pkg_resources` API. Keep the following setuptools pin so the installed watermark implementation loads.

~~~sh
speech_runtime="$HOME/.cache/advertisement-agency/speech-runtime"
uv venv --python 3.11 "$speech_runtime"
uv pip install --python "$speech_runtime/bin/python" 'chatterbox-tts==0.1.7' 'setuptools==80.9.0'
export STUDIO_CHATTERBOX_PYTHON="$speech_runtime/bin/python"
export STUDIO_CHATTERBOX_REVISION=5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18
export STUDIO_CHATTERBOX_MODEL_DIR="$HOME/.cache/advertisement-agency/chatterbox-5bb1f6ee"
"$speech_runtime/bin/python" -c 'import os; from huggingface_hub import snapshot_download; snapshot_download("ResembleAI/chatterbox", revision=os.environ["STUDIO_CHATTERBOX_REVISION"], local_dir=os.environ["STUDIO_CHATTERBOX_MODEL_DIR"], allow_patterns=["ve.pt","s3gen.pt","t3_mtl23ls_v2.safetensors","conds.pt","grapheme_mtl_merged_expanded_v1.json","Cangjie5_TC.json","README.md"])'
~~~

Set the variables in the worker environment or the local startup file. At generation time the runtime uses the pinned local directory. Using a performer recording as a voice reference also requires current permission covering synthesis and the intended use. [Chatterbox model and license](https://huggingface.co/ResembleAI/chatterbox/tree/5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18)
