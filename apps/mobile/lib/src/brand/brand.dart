import 'dart:convert';

import 'package:flutter/services.dart';

/// Name, logo, colours and domain of the product.
///
/// Everything here is read from `packages/brand/brand.json` (copied into the app by
/// `tool/sync_brand.dart`). No screen hard-codes the name, a brand colour or the domain.
class Brand {
  const Brand({
    required this.companyName,
    required this.productName,
    required this.shortName,
    required this.domain,
    required this.legalNotice,
    required this.simulatedLabel,
    required this.colors,
  });

  factory Brand.fromJson(Map<String, dynamic> json) {
    String text(String key) {
      final value = json[key];
      if (value is! String || value.isEmpty) {
        throw FormatException('brand.json: "$key" is missing');
      }
      return value;
    }

    final colors = json['colors'];
    if (colors is! Map<String, dynamic>) {
      throw const FormatException('brand.json: "colors" is missing');
    }
    return Brand(
      companyName: text('company_name'),
      productName: text('product_name'),
      shortName: json['short_name'] is String ? json['short_name'] as String : text('product_name'),
      domain: text('domain'),
      legalNotice: text('legal_notice'),
      simulatedLabel: text('simulated_label'),
      colors: BrandColors.fromJson(colors),
    );
  }

  static const assetDirectory = 'assets/brand';

  static Future<Brand> load(AssetBundle bundle) async {
    final text = await bundle.loadString('$assetDirectory/brand.json');
    return Brand.fromJson(jsonDecode(text) as Map<String, dynamic>);
  }

  final String companyName;
  final String productName;
  final String shortName;
  final String domain;
  final String legalNotice;
  final String simulatedLabel;
  final BrandColors colors;

  String logoAsset({required bool dark}) => '$assetDirectory/logo_${dark ? 'dark' : 'light'}.svg';
  String markAsset({required bool dark}) => '$assetDirectory/mark_${dark ? 'dark' : 'light'}.svg';
}

class BrandColors {
  const BrandColors({
    required this.primary,
    required this.primaryOnDark,
    required this.ink,
    required this.surface,
    required this.surfaceDark,
    required this.positive,
    required this.negative,
    required this.warning,
    required this.simulated,
  });

  factory BrandColors.fromJson(Map<String, dynamic> json) {
    Color color(String key) {
      final value = json[key];
      if (value is! String || !_hex.hasMatch(value)) {
        throw FormatException('brand.json: colour "$key" must look like #12B5A0');
      }
      return Color(0xFF000000 | int.parse(value.substring(1), radix: 16));
    }

    return BrandColors(
      primary: color('primary'),
      primaryOnDark: color('primary_on_dark'),
      ink: color('ink'),
      surface: color('surface'),
      surfaceDark: color('surface_dark'),
      positive: color('positive'),
      negative: color('negative'),
      warning: color('warning'),
      simulated: color('simulated'),
    );
  }

  static final _hex = RegExp(r'^#[0-9A-Fa-f]{6}$');

  final Color primary;
  final Color primaryOnDark;
  final Color ink;
  final Color surface;
  final Color surfaceDark;
  final Color positive;
  final Color negative;
  final Color warning;
  final Color simulated;
}
