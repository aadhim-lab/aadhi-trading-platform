import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../strings.dart';

/// Shows why a request failed, and the reference to quote to support.
class FailureView extends StatelessWidget {
  const FailureView({super.key, required this.failure, this.onRetry, this.compact = false});

  final ApiFailure failure;
  final VoidCallback? onRetry;
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final detail = Strings.failureDetail(failure);
    final reference = [?failure.code, ?failure.traceId].join(' · ');
    return Padding(
      padding: EdgeInsets.all(compact ? 12 : 24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (!compact) Icon(Icons.error_outline, size: 40, color: theme.colorScheme.error),
          if (!compact) const SizedBox(height: 12),
          Text(Strings.failureTitle(failure), style: theme.textTheme.titleMedium, textAlign: TextAlign.center),
          if (detail.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(detail, style: theme.textTheme.bodyMedium, textAlign: TextAlign.center),
          ],
          for (final error in failure.fields)
            Text('${Strings.humanise(error.field)}: ${error.message}', textAlign: TextAlign.center),
          if (failure.reasonCodes.isNotEmpty)
            Text(
              '${Strings.reason}: ${failure.reasonCodes.map(Strings.reasonCodeText).join(', ')}',
              textAlign: TextAlign.center,
            ),
          if (reference.isNotEmpty) ...[
            const SizedBox(height: 8),
            SelectableText(
              '${Strings.reference}: $reference',
              style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
              textAlign: TextAlign.center,
            ),
          ],
          if (onRetry != null) ...[
            const SizedBox(height: 16),
            FilledButton.tonal(onPressed: onRetry, child: const Text(Strings.retry)),
          ],
        ],
      ),
    );
  }
}
