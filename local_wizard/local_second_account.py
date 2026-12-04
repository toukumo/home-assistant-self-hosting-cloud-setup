#!/usr/bin/env python3
"""Launch the code-only local setup form for a new, independent backend.

This script runs on the user's Mac or PC. It creates a private new output and
never connects to, reads or changes an existing Link server or HA instance.
"""
from pathlib import Path
import hashlib
import sys


def main():
    if sys.version_info < (3, 9) or not hasattr(hashlib, 'scrypt'):
        raise SystemExit('Python 3.9 or newer with hashlib.scrypt support is required.')
    root = Path(__file__).resolve().parent.parent
    runtime = root/'selfhost_cloud_setup'/'runtime'
    bootstrap = runtime/'deployment'/'bootstrap'
    if not (bootstrap/'wizard.py').is_file() or not (runtime/'build_haos_bundle.py').is_file():
        raise SystemExit('Extract the complete setup repository ZIP first.')
    sys.path[:0] = [str(bootstrap), str(runtime)]
    import wizard_web
    wizard_web.main(packaged_root=root)


if __name__ == '__main__': main()
