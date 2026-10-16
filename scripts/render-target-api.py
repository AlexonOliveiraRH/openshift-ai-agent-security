#!/usr/bin/env python3
"""Synchronize embedded application source and pod rollout checksums."""
import argparse
import hashlib
from pathlib import Path
import sys
import yaml


class ManifestDumper(yaml.SafeDumper):
    pass


def string(dumper, value):
    return dumper.represent_scalar('tag:yaml.org,2002:str', value,
                                   style='|' if '\n' in value else None)


ManifestDumper.add_representer(str, string)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = (root / 'target-api/app.py').read_text()
    path = root / 'manifests/03-target-api.yaml'
    documents = list(yaml.safe_load_all(path.read_text()))
    digest = hashlib.sha256(source.encode()).hexdigest()
    changed = False
    for doc in documents:
        if not doc:
            continue
        if doc['kind'] == 'ConfigMap' and doc['metadata']['name'] == 'target-api-code':
            changed |= doc['data'].get('app.py') != source
            doc['data']['app.py'] = source
        if doc['kind'] == 'Deployment' and doc['metadata']['name'] in ('target-api-secured', 'target-api-unsecured'):
            annotations = doc['spec']['template']['metadata'].setdefault('annotations', {})
            changed |= annotations.get('checksum/app-code') != digest
            annotations['checksum/app-code'] = digest
    if args.check:
        if changed:
            print('Embedded source or rollout checksum is stale; run scripts/render-target-api.py.', file=sys.stderr)
        return int(changed)
    if changed:
        path.write_text(yaml.dump_all(documents, Dumper=ManifestDumper, sort_keys=False, allow_unicode=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
