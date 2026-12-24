import 'package:aadhi_contracts/api.dart' as api;

import '../session/session_controller.dart';

/// One set of rules that an approved permission allows on an account.
typedef Permitted = ({api.Mandate mandate, api.StrategyVersionDetail strategy});

/// Every approved permission of the account that still runs, one entry for each set of rules
/// it names. Suspended and retired rules are left out: the server would refuse them.
Future<List<Permitted>> readPermitted(SessionController session, String accountId) async {
  final mandates = await session.forAccount(() => session.backend.mandates(accountId));
  final now = DateTime.now();
  return [
    for (final mandate in mandates)
      if (mandate.status == api.MandateStatusEnum.APPROVED && mandate.terms.expiresAt.isAfter(now))
        for (final version in mandate.terms.strategyVersionIds)
          if (await session.backend.strategyVersion(version) case final strategy
              when strategy.status != api.StrategyStatus.SUSPENDED && strategy.status != api.StrategyStatus.RETIRED)
            (mandate: mandate, strategy: strategy),
  ];
}
