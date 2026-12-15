#!/usr/bin/env python3
"""Get Asus's firmware V1.02 for the Xonar Essence STU's controller, the way back.

    stu-original.py STU_V1_2.zip    Asus's download, or the STU_V102.bin in it

Asus's download:
https://dlcdnets.asus.com/pub/ASUS/Audio_Card/Xonar_Essence_STU/STU_V1_2.zip

Checks that it is that firmware and writes it to firmware/STU_V102.bin, for
stu-flash.py and the tests. It is not ours to publish, so it is not in this
repository. Writes nothing to the STU.
"""
import hashlib
import io
import pathlib
import sys
import zipfile

OUTPUT = pathlib.Path(__file__).resolve().parent.parent / 'firmware/STU_V102.bin'
IN_ZIP = 'STU_V1.2/STU_V102.bin'
SHA256 = '5c9879d8c673f110ce17c5c8746e7d48fc27e57b77bf57422728e0c638542678'


def load(path):
    data = pathlib.Path(path).read_bytes()
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if IN_ZIP not in archive.namelist():
                sys.exit(f'{path} does not contain {IN_ZIP}')
            data = archive.read(IN_ZIP)
    if hashlib.sha256(data).hexdigest() != SHA256:
        sys.exit(f"{path} is not Asus's firmware V1.02, nothing written")
    return data


def main():
    if len(sys.argv) != 2 or sys.argv[1] in ('-h', '--help'):
        sys.exit(__doc__)
    data = load(sys.argv[1])
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_bytes(data)
    print(f'{OUTPUT}: Asus original V1.02')


if __name__ == '__main__':
    main()
