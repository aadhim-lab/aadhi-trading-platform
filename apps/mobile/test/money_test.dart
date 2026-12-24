import 'dart:convert';
import 'dart:io';

import 'package:aadhi_sdk/aadhi_sdk.dart';
import 'package:flutter_test/flutter_test.dart';

/// The answers the backend's own money type gives, written by
/// packages/sdk/testdata/generate_vectors.py. The app's tests run in its own folder.
final Map<String, dynamic> _vectors = jsonDecode(
  File('../../packages/sdk/testdata/money_vectors.json').readAsStringSync(),
) as Map<String, dynamic>;

List<List<dynamic>> _cases(String name) => [
  for (final row in _vectors[name] as List<dynamic>) row as List<dynamic>,
];

Decimal _d(Object? text) => Decimal.parse(text! as String);

void main() {
  group("AT-07.02 V3-13.01: the money type of the phone app gives the backend's answers", () {
    test('it reads and refuses the same texts', () {
      final valid = _vectors['parse_valid'] as List<dynamic>;
      expect(valid.length, greaterThan(5));
      expect([for (final text in valid) _d(text).toString()], valid);
      for (final text in _vectors['parse_invalid'] as List<dynamic>) {
        expect(Decimal.tryParse(text as String), isNull, reason: jsonEncode(text));
      }
    });

    test('it adds, subtracts, multiplies and compares to the last digit', () {
      expect(_cases('add').length, greaterThan(40));
      for (final c in _cases('add')) {
        expect((_d(c[0]) + _d(c[1])).toString(), c[2]);
      }
      for (final c in _cases('sub')) {
        expect((_d(c[0]) - _d(c[1])).toString(), c[2]);
      }
      for (final c in _cases('mul')) {
        expect((_d(c[0]) * _d(c[1])).toString(), c[2]);
      }
      for (final c in _cases('compare')) {
        expect(_d(c[0]).compareTo(_d(c[1])).sign, c[2]);
      }
    });

    test('it rounds and divides the same way in every mode', () {
      expect(_cases('quantize').length, greaterThan(200));
      for (final c in _cases('quantize')) {
        final rounded = _d(c[0]).quantizeToStep(_d(c[1]), Rounding.fromWire(c[2] as String));
        expect(rounded.toString(), c[3], reason: '${c[0]} ${c[1]} ${c[2]}');
      }
      for (final c in _cases('divide')) {
        final divided = _d(c[0]).divide(_d(c[1]), c[2] as int, Rounding.fromWire(c[3] as String));
        expect(divided.toString(), c[4], reason: '${c[0]}/${c[1]} ${c[2]} ${c[3]}');
      }
    });
  });
}
