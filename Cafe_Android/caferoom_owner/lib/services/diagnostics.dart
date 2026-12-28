import 'dart:async';
import 'dart:convert';

import 'package:cloud_firestore/cloud_firestore.dart';
import 'package:firebase_auth/firebase_auth.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:package_info_plus/package_info_plus.dart';

/// No screen, read API, raw messages, form contents or credentials.
class Diagnostics {
  static const _channel = MethodChannel('caferoom/diagnostics');
  static final _pending = <Map<String, dynamic>>[];
  static Timer? _timer;
  static String? _owner;
  static bool _busy = false;
  static String? _version;
  static final _run = DateTime.now().microsecondsSinceEpoch;

  static void start(String owner) {
    _owner = owner;
    final previous = FlutterError.onError;
    FlutterError.onError = (details) {
      record('framework.error', error: details.exception, stack: details.stack);
      previous?.call(details);
    };
    final oldHandler = PlatformDispatcher.instance.onError;
    PlatformDispatcher.instance.onError = (error, stack) {
      record('async.error', error: error, stack: stack);
      return oldHandler?.call(error, stack) ?? false;
    };
    FirebaseAuth.instance.authStateChanges().listen((user) {
      if (user?.uid == owner) {
        record('session.start');
      } else {
        _pending.clear();
        _timer?.cancel();
        _timer = null;
      }
    });
  }

  static void record(String name,
      {int? screen,
      String? operation,
      String? area,
      Object? error,
      StackTrace? stack,
      int? item,
      num? quantity}) {
    try {
      if (_owner == null || FirebaseAuth.instance.currentUser?.uid != _owner) {
        return;
      }
      if (_pending.length >= 500) _pending.removeAt(0);
      _pending.add({
        'event': name,
        'at': DateTime.now().toUtc().toIso8601String(),
        'run': _run,
        if (screen != null) 'screen': screen,
        if (operation != null &&
            RegExp(r'^[a-zA-Z0-9_-]{1,80}$').hasMatch(operation))
          'operation': operation,
        if (area != null && RegExp(r'^[a-zA-Z0-9_]{1,60}$').hasMatch(area))
          'area': area,
        if (item != null) 'item_id': item,
        if (quantity != null && quantity.isFinite) 'qty': quantity,
        if (error != null) 'error': error.runtimeType.toString(),
        if (error is FirebaseException) 'code': error.code,
        if (stack != null)
          'frames': RegExp(r'package:caferoom_owner/[\w/]+\.dart:\d+:\d+')
              .allMatches(stack.toString())
              .take(8)
              .map((m) => m.group(0))
              .toList(),
      });
      if (error != null ||
          _pending.length >= 30 ||
          name == 'lifecycle.paused') {
        unawaited(flush());
      } else {
        _timer ??= Timer(const Duration(seconds: 5), flush);
      }
    } catch (_) {
      // Telemetry must not alter navigation or request handling.
    }
  }

  static Future<void> flush() async {
    if (_busy || _owner == null || _pending.isEmpty) return;
    _timer?.cancel();
    _timer = null;
    _busy = true;
    final batch = _pending.take(30).toList();
    _pending.removeRange(0, batch.length);
    try {
      _version ??= (await PackageInfo.fromPlatform()).version;
      for (final event in batch) {
        event['version'] = _version;
      }
      final encrypted =
          await _channel.invokeMethod<String>('seal', jsonEncode(batch));
      if (encrypted == null ||
          FirebaseAuth.instance.currentUser?.uid != _owner) {
        return;
      }
      // The Firestore SDK persists offline writes. Never block business requests.
      unawaited(
          FirebaseFirestore.instance.collection('private_debug_v1').doc().set({
        'source': 'android',
        'format': 1,
        'received': FieldValue.serverTimestamp(),
        'payload': encrypted,
      }).catchError((Object _) {}));
    } catch (_) {
      // Never send plaintext as a fallback.
    } finally {
      _busy = false;
      if (_pending.isNotEmpty) {
        _timer ??= Timer(const Duration(seconds: 5), flush);
      }
    }
  }
}
