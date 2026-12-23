import 'dart:convert';
import 'dart:io';

import 'package:aadhi_sdk/aadhi_sdk.dart';
import 'package:test/test.dart';

Map<String, dynamic> loadVectors() {
  // Tests run from the package folder; the vectors are shared with Python and TypeScript.
  final file = File('../testdata/money_vectors.json');
  return jsonDecode(file.readAsStringSync()) as Map<String, dynamic>;
}

void main() {
  final vectors = loadVectors();
  Decimal d(Object? text) => Decimal.parse(text! as String);
  List<List<dynamic>> cases(String name) =>
      [for (final row in vectors[name] as List<dynamic>) row as List<dynamic>];

  group('shared vectors (same file as Python and TypeScript)', () {
    test('parses valid decimal strings and prints them unchanged', () {
      for (final text in vectors['parse_valid'] as List<dynamic>) {
        expect(d(text).toString(), text);
      }
    });
    test('refuses invalid decimal strings', () {
      for (final text in vectors['parse_invalid'] as List<dynamic>) {
        expect(() => d(text), throwsFormatException, reason: jsonEncode(text));
        expect(Decimal.tryParse(text as String), isNull);
      }
    });
    test('adds, subtracts and multiplies exactly', () {
      for (final c in cases('add')) {
        expect((d(c[0]) + d(c[1])).toString(), c[2]);
      }
      for (final c in cases('sub')) {
        expect((d(c[0]) - d(c[1])).toString(), c[2]);
      }
      for (final c in cases('mul')) {
        expect((d(c[0]) * d(c[1])).toString(), c[2]);
      }
    });
    test('compares', () {
      for (final c in cases('compare')) {
        expect(d(c[0]).compareTo(d(c[1])).sign, c[2]);
      }
    });
    test('rounds to a step in every mode', () {
      for (final c in cases('quantize')) {
        final result = d(c[0]).quantizeToStep(d(c[1]), Rounding.fromWire(c[2] as String));
        expect(result.toString(), c[3], reason: '${c[0]} ${c[1]} ${c[2]}');
      }
    });
    test('divides in every mode', () {
      for (final c in cases('divide')) {
        final result = d(c[0]).divide(d(c[1]), c[2] as int, Rounding.fromWire(c[3] as String));
        expect(result.toString(), c[4], reason: '${c[0]}/${c[1]} ${c[2]} ${c[3]}');
      }
    });
    test('allocates without creating or losing a unit', () {
      for (final c in cases('allocate')) {
        final weights = [for (final w in c[2] as List<dynamic>) d(w)];
        final shares = allocate(d(c[0]), weights, c[1] as int);
        expect([for (final s in shares) s.toString()], c[3], reason: '${c[0]} ${c[2]}');
        expect(shares.reduce((a, b) => a + b), d(c[0]));
      }
    });
  });

  group('Decimal and Money', () {
    test('has no floating point error', () {
      expect((Decimal.parse('0.1') + Decimal.parse('0.2')).toString(), '0.3');
      final value = Money.parse('2450.35', 'INR').times(Decimal.fromInt(15));
      expect(value.toJson(), {'amount': '36755.25', 'currency': 'INR'});
    });
    test('never mixes currencies', () {
      expect(() => Money.parse('1', 'INR') + Money.parse('1', 'USD'), throwsArgumentError);
      expect(() => Money.parse('1', 'inr'), throwsArgumentError);
      expect(Money.parse('1.0', 'INR'), Money.parse('1.00', 'INR'));
      expect(Money.parse('1.0', 'INR').hashCode, Money.parse('1.00', 'INR').hashCode);
      expect(Money.parse('1', 'INR') == Money.parse('1', 'USD'), isFalse);
    });
    test('rounds to the smallest unit and never prints negative zero', () {
      expect(Money.parse('1.005', 'INR').round(Rounding.halfUp).amount.toString(), '1.01');
      expect(Money.parse('-0.004', 'INR').round(Rounding.halfEven).amount.toString(), '0.00');
      expect(
          Money.parse('0.123456789', 'BTC').round(Rounding.down).amount.toString(), '0.12345678');
    });
    test('reads and writes the contract Money shape', () {
      final wire = jsonDecode('{"amount":"1250.50","currency":"INR"}') as Map<String, dynamic>;
      final money = Money.fromJson(wire);
      expect(jsonEncode(money), '{"amount":"1250.50","currency":"INR"}');
      expect(
          () => Money.fromJson({'amount': 1250.5, 'currency': 'INR'}), throwsA(isA<TypeError>()));
    });
    test('splits money exactly', () {
      final shares = Money.parse('100.00', 'INR')
          .allocateByWeights([Decimal.fromInt(1), Decimal.fromInt(1), Decimal.fromInt(1)]);
      expect([for (final s in shares) s.amount.toString()], ['33.34', '33.33', '33.33']);
    });
  });
}
