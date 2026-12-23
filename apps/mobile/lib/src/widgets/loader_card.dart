import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../strings.dart';
import 'brand_widgets.dart';
import 'failure_view.dart';

/// One part of a screen with its own answer: loading, failed, or shown with the time it was read.
class LoaderCard<T> extends StatelessWidget {
  const LoaderCard({
    super.key,
    required this.title,
    required this.loader,
    required this.builder,
    this.simulated = false,
  });

  final String title;
  final Loader<T> loader;
  final Widget Function(BuildContext context, T value) builder;
  final bool simulated;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return ListenableBuilder(
      listenable: loader,
      builder: (context, _) {
        final value = loader.value;
        final failure = loader.failure;
        return Card(
          margin: const EdgeInsets.only(top: 16),
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(child: Text(title, style: theme.textTheme.titleMedium)),
                    if (simulated) const SimulatedBadge(),
                  ],
                ),
                const SizedBox(height: 8),
                if (failure != null) FailureView(failure: failure, onRetry: loader.load, compact: true),
                if (value != null)
                  builder(context, value.$1)
                else if (loader.loading)
                  const LinearProgressIndicator(minHeight: 2),
                if (loader.readAt != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 8),
                    child: Text(
                      '${Strings.asOf} ${Strings.moment(loader.readAt!)}',
                      style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                    ),
                  ),
              ],
            ),
          ),
        );
      },
    );
  }
}
