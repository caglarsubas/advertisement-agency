# Local video generation on Apple Silicon

The Mac worker runs Wan2.2 TI2V-5B through the Metal backend in stable-diffusion.cpp. A selected starting image conditions the neural video generator. A prompt without a starting image uses its text-to-video mode. Both paths produce a silent MP4; voice and music are assembled on the project timeline. The CUDA worker remains available for machines configured with the upstream Wan runtime.

In **Generate take → Video take**, select an **Ending image** to guide the last frame as well. Use matching camera position, lighting and object identity across the two references. Describe the movement that connects them in **Take direction**. The Metal worker constrains the opening and closing image latents and generates the intervening frames. Inspect the full action for contact, release and continuity.

The shot generation API accepts `end_reference_id` together with an explicit `reference_id` or a starting image resolved from the saved shot. The local model capability is `first_last_frame_to_video`. The take records both asset IDs and the original image hashes.

## Provision

Use an Apple Silicon machine with FFmpeg, CMake, Git and Xcode Command Line Tools. The fast preview profile needs 6.79 GB of weights. The full Wan VAE profile needs 8.18 GB. Allow additional disk space for the native build and ranged download assembly. Run the following once from the repository root. Downloads occur during this explicit setup. Subsequent generation uses local files.

```sh
runtime_dir="$HOME/.cache/advertisement-agency/runtimes/stable-diffusion.cpp"
model_dir="$HOME/.cache/advertisement-agency/models/wan22-metal"
git clone https://github.com/leejet/stable-diffusion.cpp.git "$runtime_dir"
git -C "$runtime_dir" checkout --detach 77b72a2efed78f55de26892c7e909cee001e8b83
git -C "$runtime_dir" submodule update --init -- ggml
cmake -S "$runtime_dir" -B "$runtime_dir/build" -DSD_METAL=ON -DSD_WEBP=OFF -DSD_WEBM=OFF -DCMAKE_BUILD_TYPE=Release
cmake --build "$runtime_dir/build" --config Release --target sd-cli -j 4
uv run python scripts/provision_mac_motion.py "$model_dir"
export STUDIO_WAN_METAL_DIR="$model_dir"
export STUDIO_SD_CLI="$runtime_dir/build/bin/sd-cli"
export STUDIO_WAN_METAL_DECODER=fast
```

Use those environment settings in the process running the generation worker. Setup fetches pinned files with resumable chunks and verifies each SHA-256 digest. Generation verifies the runtime commit identifier and weight files before inference. The project records the seed, mode, dimensions, sampling steps and weight digests with each generated take.

The default uses 12 Euler steps at 512 pixels on the long edge. `STUDIO_WAN_METAL_DECODER=fast` selects the tiny Wan2.2 neural encoder/decoder. To use the full Wan VAE, provision with `--decoder both` (or `full`) and set `STUDIO_WAN_METAL_DECODER=full`. Full mode uses temporal batching and requires independent shot review. The default lock serializes native inference across processes. If separate service accounts share a GPU, set `STUDIO_WAN_METAL_LOCK_FILE` to the same writable host path in every worker. The device-lock wait and native inference each have a two-hour timeout. The OS releases the slot after the last owning host/child process exits.

On an Apple M5 Max with 128 GiB unified memory, a five-second 512×288 image-conditioned shot took 80.92 seconds end to end, including checksum verification and encoding. The H.264 export contains 80 distinct frames at 16 fps. A three-frame visual review showed a recognizable reference at the opening, followed by shape duplication, color drift and smearing. This take failed creative review for the product advertisement. Another five-second lifestyle take generated through the studio preserved the product geometry and was selected for the internal edit.

An earlier 640-pixel, 14-step experiment with the full VAE, spatial tiling and forced direct convolutions took 127.45 seconds for denoising alone. The first of eight decode tiles took 495.62 seconds under concurrent Metal use; we stopped that experiment. The stopped run and completed preview used different resolutions, step counts and decoder settings. Performance and visual quality of the temporal-batched finishing option still need a completed local render.

To trade more time for additional detail, set `STUDIO_WAN_METAL_STEPS` (1–50) and `STUDIO_WAN_METAL_WIDTH` (512, 640, 768, 832, 1024 or 1280). The model generates a 4n+1 frame window at 16 fps. FFmpeg crops and trims that window to the requested project aspect and duration. Model quality and shot continuity require visual review.

## Interpreting the pilot

The native runtime anchors the first image latent. That accounts for an accurate opening image even when later frames drift. In a separate CPU-only control, the codec author’s PyTorch implementation encoded/decoded 33 copies of the same reference using the pinned tiny weights. At frames 0, 15 and 31, mean absolute pixel error was 2.61, 2.75 and 2.76 on a 0–255 scale. The static control preserved a single bottle; the source of drift in the generated take remains unresolved.

The pinned native I2V example uses a 33-frame shot, 832×480 class dimensions, Euler sampling, CFG 6 and flow shift 3. Its CLI defaults to 20 sampling steps. For a controlled 2-second retake use width 832, 20 steps, and `STUDIO_WAN_METAL_CFG=6`. Retain reference identity, seed and scene content when comparing takes. Wan’s original configuration uses 50 steps, guidance 5, shift 5 and 24 fps with its full VAE. Both profiles require shot-by-shot creative review. [Native example](https://github.com/leejet/stable-diffusion.cpp/blob/77b72a2efed78f55de26892c7e909cee001e8b83/docs/wan.md) · [Wan defaults](https://github.com/Wan-Video/Wan2.2/blob/main/wan/configs/wan_ti2v_5B.py) · [Tiny codec reference implementation](https://github.com/madebyollin/taehv/blob/9055eee0391548d1787938d040a161cbe396bf98/taehv.py)

## Sources

The Wan checkpoint, quantized transformer and UMT5/full VAE repositories declare Apache 2.0. The tiny neural codec and native runtime declare the MIT license. A project’s media and performers retain their own rights requirements. [Pinned tiny Wan2.2 codec and license](https://github.com/madebyollin/taehv/tree/9055eee0391548d1787938d040a161cbe396bf98) · [Wan model card](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B/tree/921dbaf3f1674a56f47e83fb80a34bac8a8f203e) · [Quantized transformer](https://huggingface.co/QuantStack/Wan2.2-TI2V-5B-GGUF/tree/57437632ddd08bdcbd1508c866aa22e126ed51d2) · [UMT5 text encoder](https://huggingface.co/city96/umt5-xxl-encoder-gguf/tree/b535255bee98c2b0a59ea7c0ae2dcd0c6657b3b7) · [Wan VAE](https://huggingface.co/Comfy-Org/Wan-2.2/tree/5df3a4a3ed0628002308022198249dbbbd045d09) · [Native Wan instructions](https://github.com/leejet/stable-diffusion.cpp/blob/77b72a2efed78f55de26892c7e909cee001e8b83/docs/wan.md)
