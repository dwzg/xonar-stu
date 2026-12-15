# Development

## Build

Needs [rustup](https://rustup.rs), `arm-none-eabi-objcopy` (binutils) and Python 3.11:

    python3 rust/image.py

writes `rust/STU_V200.bin`. `rust/rust-toolchain.toml` fixes the compiler, so everybody gets
the same bytes, and rustup downloads it when needed.

## Test

    python3 -m venv venv && venv/bin/pip install unicorn==2.1.4
    venv/bin/python tests/test_bitperfect.py    # LED service
    venv/bin/python tests/test_stu_flash.py     # flashing tool, against a simulated bootloader
    venv/bin/python tests/test_original.py      # Asus's firmware, its fault
    venv/bin/python tests/test_rust.py          # new firmware, 3 minutes
    venv/bin/python tests/mutants.py            # do the tests notice faults? 10 minutes
    venv/bin/python tests/test_cm_patch.py      # the USB chip's patch

`tests/stu_emu.py` runs a firmware image in an emulator, with the chips around the controller
simulated. Tests that need Asus's firmware are skipped until `tools/stu-original.py` has
run; see [flashing](flashing.md#choose-an-image). Those of the USB chip's patch need a dump
of its firmware, see [there](cm6631a-firmware.md#the-dump). CI has neither.

On the real device, with headphones off:

    sudo tests/test_device.py             # plays silence at all rates, 2 minutes
    sudo tests/test_device.py watchdog    # makes the new firmware hang; it has to come back

## Change the firmware

`cargo fmt` and `cargo clippy --release -- -D warnings` in `rust/` have to pass. After a
change, put the SHA-256 that `image.py` prints into `tools/stu-flash.py`. It is how the tool
recognises the image, and a test fails while it is wrong.

## Release

CI builds and tests the image on each push, and keeps it as an artifact.

1. Set the version in `rust/Cargo.toml`, and the hash and name in `tools/stu-flash.py`.
2. Push, and flash the image that CI built. Run `tests/test_device.py` and listen.
3. Update "What was tested" in the main README.
4. Write `docs/releases/v2.00.md`, the text of the release.
5. Tag it, for example `v2.00`, and push the tag. CI then creates the release with the image
   that it has built and tested.
