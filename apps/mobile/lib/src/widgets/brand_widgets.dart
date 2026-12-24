import 'package:flutter_svg/flutter_svg.dart';
import 'package:material_ui/material_ui.dart';

import '../brand/app_theme.dart';
import '../brand/brand.dart';
import '../strings.dart';

/// Gives every screen the brand without passing it through each constructor.
class BrandScope extends InheritedWidget {
  const BrandScope({super.key, required this.brand, required super.child});

  final Brand brand;

  static Brand of(BuildContext context) => context.dependOnInheritedWidgetOfExactType<BrandScope>()!.brand;

  @override
  bool updateShouldNotify(BrandScope oldWidget) => oldWidget.brand != brand;
}

class BrandLogo extends StatelessWidget {
  const BrandLogo({super.key, this.height = 40, this.markOnly = false});

  final double height;
  final bool markOnly;

  @override
  Widget build(BuildContext context) {
    final brand = BrandScope.of(context);
    final dark = Theme.of(context).brightness == Brightness.dark;
    return SvgPicture.asset(
      markOnly ? brand.markAsset(dark: dark) : brand.logoAsset(dark: dark),
      height: height,
      semanticsLabel: brand.shortName,
    );
  }
}

/// The strip that sits above every signed-in screen: results here are simulated.
class SimulatedBanner extends StatelessWidget {
  const SimulatedBanner({super.key});

  /// Every screen reserves this much under its title.
  static const height = 28.0;

  @override
  Widget build(BuildContext context) {
    final brand = BrandScope.of(context);
    final colors = SemanticColors.of(context);
    return Semantics(
      container: true,
      label: '${brand.simulatedLabel}. ${Strings.paperOnly}',
      child: ExcludeSemantics(
        child: Container(
          width: double.infinity,
          height: height,
          color: colors.simulated,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 2),
          // With very large text the words grow as far as the strip allows and are never cut off.
          child: FittedBox(
            fit: BoxFit.scaleDown,
            child: Text(
              '${brand.simulatedLabel} · ${Strings.paperOnly}',
              style: Theme.of(context).textTheme.labelMedium
                  ?.copyWith(color: colors.onSimulated, fontWeight: FontWeight.w600),
            ),
          ),
        ),
      ),
    );
  }
}

/// Marks one item (an account, an order, a result) as simulated.
class SimulatedBadge extends StatelessWidget {
  const SimulatedBadge({super.key});

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        border: Border.all(color: colors.simulated),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Text(
        BrandScope.of(context).simulatedLabel,
        style: Theme.of(context).textTheme.labelSmall?.copyWith(
          color: Theme.of(context).brightness == Brightness.dark
              ? Theme.of(context).colorScheme.onSurface
              : colors.simulated,
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }
}

class LegalNotice extends StatelessWidget {
  const LegalNotice({super.key});

  @override
  Widget build(BuildContext context) => Text(
    BrandScope.of(context).legalNotice,
    textAlign: TextAlign.center,
    style: Theme.of(context).textTheme.bodySmall?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant),
  );
}
