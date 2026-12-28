#!/usr/bin/env python3
"""Validate all GLB files in a folder recursively."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tank_exporter.gltf_tools import validate_glb


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path, help='folder or one .glb file')
    args = parser.parse_args()
    files = [args.path] if args.path.is_file() else sorted(args.path.rglob('*.glb'))
    if not files:
        print('No GLB files found.')
        return 2
    results = []
    errors = []
    for file in files:
        try:
            results.append(validate_glb(file))
            print(f"OK  {file}  nodes={results[-1]['nodes']} meshes={results[-1]['meshes']} animations={results[-1]['animations']}")
        except Exception as exc:
            errors.append({'file': str(file), 'error': f'{type(exc).__name__}: {exc}'})
            print(f'ERR {file}: {exc}')
    report = {'files': len(files), 'ok': len(results), 'failed': len(errors), 'results': results, 'errors': errors}
    print(json.dumps({'files': report['files'], 'ok': report['ok'], 'failed': report['failed']}, indent=2))
    return 0 if not errors else 1


if __name__ == '__main__':
    raise SystemExit(main())
