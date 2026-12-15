#!/usr/bin/env python3
"""Build the firmware and make STU_V200.bin or so, 16 KB like Asus's image."""
import hashlib
import pathlib
import subprocess
import tomllib

HERE = pathlib.Path(__file__).parent
ELF = HERE / 'target/thumbv6m-none-eabi/release/stu'
MAJOR, MINOR, _ = tomllib.loads((HERE / 'Cargo.toml').read_text())['package']['version'].split('.')
IMAGE = HERE / f'STU_V{MAJOR}{int(MINOR):02}.bin'
SIZE = 0x4000

if __name__ == '__main__':
    subprocess.run(['cargo', 'build', '--release'], cwd=HERE, check=True)
    subprocess.run(['arm-none-eabi-objcopy', '-O', 'binary', ELF, IMAGE], check=True)
    code = IMAGE.read_bytes()
    assert len(code) < SIZE
    image = code.ljust(SIZE, b'\0')
    IMAGE.write_bytes(image)
    print(f'{IMAGE.name}: {len(code)} bytes of code, SHA-256 {hashlib.sha256(image).hexdigest()}')
