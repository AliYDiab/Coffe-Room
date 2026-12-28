# Private CafeRoom diagnostics

Both clients send encrypted batches to the Firestore collection `private_debug_v1`.
There is no in-app viewer. Existing EXEs and APKs must be replaced with builds
that contain this feature.

## Read the logs

Run these commands from the project root on the developer Windows account
that generated the key. Output is one JSON event per line.

```powershell
python scripts/read_debug.py --errors --batches 200
python scripts/read_debug.py --item 42 --batches 500
python scripts/read_debug.py --operation EXAMPLE_REQUEST_ID
python scripts/read_debug.py --source android
```

The reader needs Python, google-cloud-firestore, cryptography and pywin32,
the local Firestore credentials at `cafe/firebase_key.json`, and the protected
private key at `%USERPROFILE%\.caferoom\diagnostics-v1.dpapi`. Windows DPAPI
binds decryption to this user profile. Keep the profile and key recoverable.
Never bundle the private key with either client. A lost key makes existing
ciphertext unreadable. Anyone with access to the unlocked developer account
and Firestore credentials can run the reader.

## Investigate a mismatch

1. Filter by numeric product ID. For an inventory update, compare the
   `items` event's previous and current quantities. Price-only updates may
   have equal quantities. A null fixed stock means unlimited.
2. Use `links` to match receipt lines, stock history and session IDs.
   A single sale produces multiple events. Count changes from the items or
   ingredients table once. Stock history describes the same changes.
3. Match a phone request ID across submission, receipt, application,
   acknowledgement and duplicate handling. Compare `data.cached` with
   `data.received` to check mobile cache use.
4. Read the error class, available error code and source frames. Expand the
   batch limit if offline delivery put related events in different uploads.
   Event times use device clocks. The query selects recent batches by server
   arrival. A restored backup may replay records. Use the change token to
   recognize these.

## Coverage and limits

The desktop records committed row changes for the tables listed in
`cafe/diagnostics.py`. SQLite stages IDs, timestamps and quantities in
`_debug_changes` before local encryption. This transient table can appear
in database backups. The encrypted retry queue is `debug-v1.sqlite` beside
the POS database. The queues are bounded at roughly 100,000 staged changes,
20,000 sealed batches and 8,192 in-memory app events. When offline, preserve
the retry file with the installation. Closing the POS before upload leaves
sealed batches for a later run.

The Android app records operational events after owner authentication.
It submits encrypted batches through the Firestore SDK with offline persistence.
Early startup failures, abrupt process termination, rejected writes and
exhausted queues can leave gaps. Logs are diagnostic evidence, not an
authoritative inventory ledger. Neither client records passwords, keystrokes,
customer names, payment details, raw barcode contents or exception messages
in these events. A separate data store may contain those business records.

Remote batches have no automatic expiration. Monitor Firestore usage.
The client rules deny reads and allow the authenticated owner app to create
only Android envelopes. The desktop uses Admin credentials. Encryption keeps
event contents private even from a Firestore reader without the developer key.
The envelope exposes source, format, server receipt time and ciphertext length.
