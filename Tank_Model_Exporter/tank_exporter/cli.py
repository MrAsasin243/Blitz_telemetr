from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import traceback

from .discovery import (TankJob, discover_all_tanks, find_metadata_for_scene,
                        infer_local_collision, normalize_tanks_root)
from .exporter import create_vehicle_glb, create_armor_glb, _select_scene_file
from .gltf_tools import make_blender_compatible, validate_glb


def _export_job(job: TankJob, output: Path, game_data: Path | None, max_tex: int,
                skin: str, all_skins: bool, no_armor: bool):
    output.mkdir(parents=True, exist_ok=True)
    skin_indices = [0, 1, 2] if all_skins else [{'default': 0, 'skin': 1, 'skin2': 2}[skin]]
    result = None
    blender_copies = []
    model_reports = []
    for skin_index in skin_indices:
        result = create_vehicle_glb(
            job.scene_file, output, xml_path=job.xml_file, yaml_path=job.parameter_file,
            game_data=game_data, max_tex=max_tex, skin_index=skin_index,
            scene_file=job.scene_file, collision_file=job.collision_file)
        stem, pivots, _rig, metadata = result
        suffix = ('', '_skin', '_skin2')[skin_index] if skin_index < 3 else f'_config{skin_index}'
        model_file = output / f'{stem}{suffix}.glb'
        blender_file = output / f'{stem}{suffix}_blender.glb'
        make_blender_compatible(model_file, blender_file)
        model_reports.append(validate_glb(model_file))
        blender_copies.append(validate_glb(blender_file))
    armor_report = None
    if result and not no_armor:
        stem, pivots, _rig, metadata = result
        armor_path = create_armor_glb(job.collision_file, output, stem, pivots, metadata['parts'], job.xml_file,
                                      visual=metadata)
        if armor_path:
            armor_report = validate_glb(armor_path)
    summary = {'vehicle': job.name, 'nation': job.nation, 'models': model_reports,
               'blenderCompatibleCopies': blender_copies, 'armor': armor_report,
               'missingMetadata': {'xml': job.xml_file is None, 'yaml': job.parameter_file is None,
                                   'collision': job.collision_file is None}}
    (output / 'build_manifest.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return output


def _run_single(args):
    tank_path = Path(args.tank).expanduser().resolve()
    scene = _select_scene_file(tank_path)
    meta_job = None
    if args.tanks_root:
        meta_job = find_metadata_for_scene(scene, args.tanks_root)
    xml = Path(args.xml).expanduser().resolve() if args.xml else (meta_job.xml_file if meta_job else None)
    yaml_file = Path(args.yaml).expanduser().resolve() if args.yaml else (meta_job.parameter_file if meta_job else None)
    collision = Path(args.collision).expanduser().resolve() if args.collision else (
        meta_job.collision_file if meta_job else infer_local_collision(scene, scene.parent))
    stem = scene.stem.removesuffix('.sc2')
    nation = meta_job.nation if meta_job else 'local'
    params = meta_job.yaml_data if meta_job else {}
    job = TankJob(stem, nation, yaml_file, params, scene, collision, xml)
    game_data = Path(args.game_data).expanduser().resolve() if args.game_data else (
        normalize_tanks_root(args.tanks_root)[0] if args.tanks_root else scene.parent)
    _export_job(job, Path(args.out).expanduser().resolve(), game_data, args.max_tex,
                args.skin, args.all_skins, args.no_armor)
    return 0


def _run_all(args):
    tanks_root, _model_root, _data_root = normalize_tanks_root(args.tanks_root)
    jobs = discover_all_tanks(tanks_root)
    if args.only:
        token = args.only.lower()
        jobs = [job for job in jobs if token in (job.name + '/' + job.nation + '/' + str(job.parameter_file)).lower()]
    if args.limit:
        jobs = jobs[:args.limit]
    if not jobs:
        print('No exportable tanks found. Check the --tanks-root path and client version.')
        return 2
    output_root = Path(args.out).expanduser().resolve()
    game_data = Path(args.game_data).expanduser().resolve() if args.game_data else tanks_root
    report = []
    print(f'Found {len(jobs)} tank model(s). Output: {output_root}')
    for index, job in enumerate(jobs, 1):
        relative_out = Path(job.nation) / job.name
        tank_out = output_root / relative_out
        print(f'[{index}/{len(jobs)}] {job.nation}/{job.name}')
        try:
            _export_job(job, tank_out, game_data, args.max_tex, 'default', False, args.no_armor)
            report.append({'nation': job.nation, 'tank': job.name, 'status': 'ok',
                           'scene': str(job.scene_file), 'xml': str(job.xml_file) if job.xml_file else None,
                           'yaml': str(job.parameter_file) if job.parameter_file else None,
                           'collision': str(job.collision_file) if job.collision_file else None,
                           'output': str(tank_out)})
        except Exception as exc:
            print(f'  ERROR: {type(exc).__name__}: {exc}')
            if args.verbose:
                traceback.print_exc()
            report.append({'nation': job.nation, 'tank': job.name, 'status': 'error',
                           'error': f'{type(exc).__name__}: {exc}', 'scene': str(job.scene_file)})
    output_root.mkdir(parents=True, exist_ok=True)
    report_path = output_root / 'export_report.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    ok = sum(row['status'] == 'ok' for row in report)
    failed = len(report) - ok
    print(f'Batch complete: OK={ok}, failed={failed}. Report: {report_path}')
    return 0 if failed == 0 else 1


def build_parser():
    parser = argparse.ArgumentParser(
        prog='tank-exporter',
        description='Standalone Tanks Blitz tank model exporter (DAVA SC2/SCG -> GLB).',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    sub = parser.add_subparsers(dest='command', required=True)

    single = sub.add_parser('single', help='export one tank from an extracted folder or exact .sc2 file')
    single.add_argument('--tank', required=True, help='path to a tank asset directory or its visual .sc2 file')
    single.add_argument('--out', required=True, help='output directory')
    single.add_argument('--tanks-root', help='optional Data/3d/Tanks root to auto-resolve YAML, XML and collision mesh')
    single.add_argument('--xml', help='optional vehicle XML path (.xml)')
    single.add_argument('--yaml', help='optional vehicle parameter YAML path (.yaml)')
    single.add_argument('--collision', help='optional collision scene .sc2')
    single.add_argument('--game-data', help='optional Data/3d/Tanks directory used to resolve shared textures')
    single.add_argument('--max-tex', type=int, default=2048)
    single.add_argument('--skin', choices=('default', 'skin', 'skin2'), default='default')
    single.add_argument('--all-skins', action='store_true')
    single.add_argument('--no-armor', action='store_true')
    single.set_defaults(func=_run_single)

    all_parser = sub.add_parser('all', help='scan Parameters and export all tanks found under a full game Data tree')
    all_parser.add_argument('--tanks-root', required=True,
                            help='path to Data, Data/3d, or Data/3d/Tanks (recommended: Data/3d/Tanks)')
    all_parser.add_argument('--out', required=True, help='batch output directory')
    all_parser.add_argument('--game-data', help='override texture lookup root; defaults to normalized Data/3d/Tanks')
    all_parser.add_argument('--max-tex', type=int, default=2048)
    all_parser.add_argument('--only', help='optional substring filter for nation/model/parameter path')
    all_parser.add_argument('--limit', type=int, default=0, help='export only the first N discovered tanks (0 = all)')
    all_parser.add_argument('--no-armor', action='store_true')
    all_parser.add_argument('--verbose', action='store_true')
    all_parser.set_defaults(func=_run_all)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, 'max_tex', 0) < 64:
        parser.error('--max-tex must be at least 64')
    if getattr(args, 'limit', 0) < 0:
        parser.error('--limit cannot be negative')
    return args.func(args)
