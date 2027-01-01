"""Make and check the folder of generate.py's --output before the model loads.

generate.py writes its files only after the model ran, so a folder that is
missing or read-only loses the mesh (sd:16726). argparse reads the same
arguments as generate.py's, so `--output=x`, `--out x` and the last of two
mean the same here.
"""

import argparse
import os
import sys


def main(argv):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--output", nargs="?", default="output_3d")
    args, _ = parser.parse_known_args(argv)
    if args.help or args.output is None:
        return None  # generate.py prints its help, or the missing value
    folder = os.path.dirname(args.output) or "."
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        return f"trellis.sh: cannot make the --output folder {folder}: {exc.strerror}"
    if not os.access(folder, os.W_OK | os.X_OK):
        return f"trellis.sh: the --output folder {folder} is not writable"
    for suffix in (".glb", ".obj", "_basecolor.png"):
        path = args.output + suffix
        if os.path.isdir(path) or (os.path.exists(path) and not os.access(path, os.W_OK)):
            return f"trellis.sh: --output cannot replace {path}"
    return None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
