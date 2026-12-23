import 'package:material_ui/material_ui.dart';

import 'brand.dart';

/// Colours with a meaning (gain, loss, warning, simulated), available from the theme as
/// `Theme.of(context).extension<SemanticColors>()`.
class SemanticColors extends ThemeExtension<SemanticColors> {
  const SemanticColors({
    required this.positive,
    required this.negative,
    required this.warning,
    required this.simulated,
    required this.onSimulated,
  });

  final Color positive;
  final Color negative;
  final Color warning;
  final Color simulated;
  final Color onSimulated;

  static SemanticColors of(BuildContext context) => Theme.of(context).extension<SemanticColors>()!;

  @override
  SemanticColors copyWith() => this;

  @override
  SemanticColors lerp(SemanticColors? other, double t) => t < 0.5 ? this : other ?? this;
}

ThemeData buildTheme(Brand brand, Brightness brightness) {
  final c = brand.colors;
  final dark = brightness == Brightness.dark;
  final primary = dark ? c.primaryOnDark : c.primary;
  final surface = dark ? c.surfaceDark : c.surface;
  final scheme = ColorScheme.fromSeed(seedColor: c.primary, brightness: brightness).copyWith(
    primary: primary,
    // The brand teal is too light for white text; ink on teal passes contrast in both themes.
    onPrimary: c.ink,
    surface: surface,
    onSurface: dark ? c.surface : c.ink,
    error: c.negative,
  );
  return ThemeData(
    colorScheme: scheme,
    scaffoldBackgroundColor: surface,
    appBarTheme: AppBarTheme(
      backgroundColor: surface,
      foregroundColor: scheme.onSurface,
      elevation: 0,
      scrolledUnderElevation: 1,
    ),
    navigationBarTheme: NavigationBarThemeData(
      backgroundColor: surface,
      indicatorColor: primary.withValues(alpha: 0.2),
    ),
    cardTheme: CardThemeData(
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: scheme.outlineVariant),
      ),
    ),
    extensions: [
      SemanticColors(
        positive: c.positive,
        negative: c.negative,
        warning: c.warning,
        simulated: c.simulated,
        onSimulated: c.surface,
      ),
    ],
  );
}
