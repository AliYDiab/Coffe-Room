"""Developer-only reader. Keep this script and the DPAPI key out of app builds."""
import argparse
import base64
import json
from pathlib import Path
import sys

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def private_key():
    import win32crypt
    path = Path.home() / '.caferoom' / 'diagnostics-v1.dpapi'
    raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1]
    return serialization.load_der_private_key(raw, password=None)


def decode(key, payload):
    raw = base64.b64decode(payload, validate=True)
    offset = key.key_size // 8
    secret = key.decrypt(raw[:offset], padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    data = AESGCM(secret).decrypt(raw[offset:offset+12], raw[offset+12:], None)
    return json.loads(data)


def main():
    from google.cloud import firestore
    parser = argparse.ArgumentParser(description='Read recent encrypted CafeRoom diagnostic batches')
    parser.add_argument('--batches', type=int, default=50)
    parser.add_argument('--item', type=int)
    parser.add_argument('--operation')
    parser.add_argument('--errors', action='store_true')
    parser.add_argument('--source', choices=['desktop', 'android'])
    args = parser.parse_args()
    key = private_key()
    path = Path(__file__).resolve().parents[1] / 'cafe' / 'firebase_key.json'
    cloud = firestore.Client.from_service_account_json(str(path))
    docs = cloud.collection('private_debug_v1').order_by(
        'received', direction=firestore.Query.DESCENDING).limit(args.batches)
    result = []
    for doc in docs.stream():
        data = doc.to_dict()
        if args.source and args.source != data.get('source'):
            continue
        try:
            for event in decode(key, data['payload']):
                if args.errors and not event.get('error'):
                    continue
                if args.operation and event.get('operation') != args.operation:
                    continue
                if args.item is not None:
                    links = event.get('links', '').split(',')
                    if (event.get('item_id') != args.item and
                            f'item_id={args.item}' not in links and
                            not (event.get('area') == 'items' and event.get('record_id') == args.item)):
                        continue
                result.append({**event, 'source': data['source']})
        except Exception as exc:
            print(f'Unreadable batch {doc.id} ({type(exc).__name__})', file=sys.stderr)
    for record in sorted(result, key=lambda x: x.get('at', '')):
        print(json.dumps(record, ensure_ascii=True))


if __name__ == '__main__':
    main()
