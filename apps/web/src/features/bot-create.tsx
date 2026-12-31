"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CheckboxField, SelectField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { formatMoney, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { readGoal } from "@/lib/goal";
import { useBacktests, useInstrument, useInstruments, useMe, useRiskPolicy, useSetUpBot, useStrategies } from "@/lib/queries";
import { canTrade } from "@/lib/roles";
import { parameterName, readPath, readWeights, readableSummary, tunableChoices, type Spec } from "@/lib/spec";
import { BackToBots } from "./bots";
import { EvidenceCard } from "./evidence-card";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";
import { useGoalMarket } from "./strategy-goal";
import { Notice } from "./trade";
import { versionInForce } from "./version-approval";

type Strategy = Schemas["Strategy"];
type Account = Schemas["Account"];
type When = "CONTINUOUS" | "MARKET_HOURS" | "INTERVAL" | "DAILY";

const MAX_INSTRUMENTS = 20;
const usable = (strategy: Strategy) => strategy.versions.length > 0 && strategy.status !== "SUSPENDED" && strategy.status !== "RETIRED";

export function NewBotScreen({ strategyId }: { strategyId: string }) {
  const { account, isLoading, error, retry } = useAccount();
  const strategies = useStrategies();
  const me = useMe();
  const roles = me.data?.membership.roles ?? [];
  const rows = (strategies.data?.pages.flatMap((page) => page.items) ?? []).filter(usable);
  return (
    <>
      <BackToBots />
      <PageHeader title="New bot">
        <span>It trades simulated money, inside the bounds you set here.</span>
      </PageHeader>
      {isLoading || strategies.isPending || me.isPending ? (
        <Loading rows={6} label="Loading the form" />
      ) : error ? (
        <Failure error={error} onRetry={retry} what="accounts" />
      ) : strategies.isError ? (
        <Failure error={strategies.error} onRetry={() => void strategies.refetch()} what="strategies" />
      ) : !account || account.kind !== "PAPER" ? (
        <Notice>A bot needs a paper account. Create one on the Accounts screen or choose one at the top of the page.</Notice>
      ) : !canTrade(roles) ? (
        <Notice>Your role can see bots but not create them.</Notice>
      ) : rows.length === 0 ? (
        <Card>
          <Empty
            title="No strategy is ready to run"
            action={
              <Link href="/strategies" className={buttonClass("primary")}>
                Go to Strategies
              </Link>
            }
          >
            A bot follows a saved version of a strategy. Write one and test it first.
          </Empty>
        </Card>
      ) : (
        <BotForm key={account.account_id} account={account} strategies={rows} initial={strategyId} personal={roles.includes("RETAIL_TRADER")} />
      )}
    </>
  );
}

function daysAhead(days: number): string {
  return new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);
}

const SIMULATED = ["SIM", "SIM2"] as const;

/** Everything that both simulated exchanges list in this currency, two listings each. */
function EveryPair({ currency, onPick }: { currency: string; onPick: (ids: readonly string[]) => void }) {
  const first = useInstruments({ q: "", assetClass: "", venue: SIMULATED[0] });
  const second = useInstruments({ q: "", assetClass: "", venue: SIMULATED[1] });
  const rows = (found: typeof first) => (found.data?.pages[0]?.items ?? []).filter((row) => row.status === "ACTIVE" && row.quote_currency === currency);
  const pairs = rows(second).flatMap((row) => {
    const twin = rows(first).find((item) => item.symbol === row.symbol && item.asset_class === row.asset_class);
    return twin ? [twin.instrument_id, row.instrument_id] : [];
  });
  if (pairs.length === 0) return null;
  return (
    <Button size="sm" onClick={() => onPick(pairs.slice(0, MAX_INSTRUMENTS))}>
      Add everything both simulated exchanges list
    </Button>
  );
}

/** The strategy's latest version and what its tests say, shown before it is given money. */
function Evidence({ strategy, versionId }: { strategy: Strategy; versionId: string }) {
  const tests = useBacktests(strategy.strategy_id);
  if (strategy.kind === "ARBITRAGE") {
    return (
      <Notice>
        <p>
          These rules cannot be tested on past prices. The gaps on the simulated exchanges are made by us, so a gain here says nothing about a real market. There most gaps are
          smaller than the costs, and faster traders close the others.
        </p>
      </Notice>
    );
  }
  if (tests.isPending || tests.isError) return null;
  const judged = tests.data.pages.flatMap((page) => page.items).filter((test) => test.request.strategy_version_id === versionId && test.assessment);
  if (judged.some((test) => test.assessment!.verdict === "PASSES_RESEARCH_GATE")) {
    return <p className="text-xs text-fg-muted">A test of these rules passed the research check. That says nothing certain about what comes next.</p>;
  }
  return (
    <Notice>
      <p>
        {judged.length === 0 ? "These rules have not been tested on past prices." : "No test of these rules has passed the research check."} You can still run them with
        simulated money, to learn how they behave.
      </p>
      <Link href={`/strategies/${strategy.strategy_id}`} className="font-medium text-accent-text hover:underline">
        See its tests
      </Link>
    </Notice>
  );
}

function BotForm({ account, strategies, initial, personal }: { account: Account; strategies: readonly Strategy[]; initial: string; personal: boolean }) {
  const router = useRouter();
  const [strategyId, setStrategyId] = useState(() => (strategies.find((item) => item.strategy_id === initial) ?? strategies.find(versionInForce) ?? strategies[0]!).strategy_id);
  const strategy = strategies.find((item) => item.strategy_id === strategyId) ?? strategies[0]!;
  const newest = strategy.versions[strategy.versions.length - 1]!;
  const approved = versionInForce(strategy);
  const version = approved ?? newest;
  const spec = version.spec as Spec;
  const weights = readWeights(spec);
  const goal = readGoal(spec);
  const assetClasses = useGoalMarket(goal);
  const [name, setName] = useState("");
  const [picked, setPicked] = useState<readonly string[]>([]);
  const [adding, setAdding] = useState(false);
  const instrumentIds = weights ? Object.keys(weights) : strategy.kind === "GRID" ? picked.slice(0, 1) : picked;
  const first = useInstrument(instrumentIds[0] ?? "");
  const currency = first.data?.quote_currency ?? account.base_currency;
  const policy = useRiskPolicy(account.account_id);
  // Empty until typed: then the strategy's own goal, or the usual start, is what the form offers.
  const [typedCapital, setCapital] = useState<string | null>(null);
  const [typedLoss, setLoss] = useState<string | null>(null);
  const capital = typedCapital ?? goal?.capital.amount ?? "100000";
  const loss = typedLoss ?? goal?.max_loss.amount ?? "5000";
  const [until, setUntil] = useState(() => daysAhead(30));
  const [when, setWhen] = useState<When>("CONTINUOUS");
  const [minutes, setMinutes] = useState("15");
  const [time, setTime] = useState("09:30");
  const [tuned, setTuned] = useState<Record<string, string>>({});
  const [agreed, setAgreed] = useState(false);
  const setUp = useSetUpBot();
  const propose = useIdempotencyKey();
  const approve = useIdempotencyKey();
  const create = useIdempotencyKey();

  const choices = tunableChoices(spec);
  const capitalText = plainDecimal(capital);
  const lossText = plainDecimal(loss);
  const inside = (text: string, most: Schemas["Money"] | undefined) => !most || Decimal.from(text).compare(most.amount) <= 0;
  const capitalInside = !isPositiveDecimal(capitalText) || inside(capitalText, goal?.capital);
  const lossInside = !isPositiveDecimal(lossText) || inside(lossText, goal?.max_loss);
  const capitalOk = isPositiveDecimal(capitalText) && capitalInside;
  const lossOk = isPositiveDecimal(lossText) && lossInside && (!capitalOk || Decimal.from(lossText).compare(capitalText) <= 0);
  const minutesOk = when !== "INTERVAL" || (/^\d{1,4}$/.test(minutes) && Number.parseInt(minutes, 10) >= 1 && Number.parseInt(minutes, 10) <= 1440);
  const timeOk = when !== "DAILY" || /^\d{2}:\d{2}$/.test(time);
  const untilOk = until > daysAhead(0) && until <= daysAhead(365);
  const gaps = strategy.kind === "ARBITRAGE";
  const needsMore = instrumentIds.length < (gaps ? 2 : 1);
  const maxed = weights !== null || instrumentIds.length >= (strategy.kind === "GRID" ? 1 : MAX_INSTRUMENTS);
  const ready = approved !== undefined && name.trim() !== "" && first.data !== undefined && !(gaps && needsMore) && capitalOk && lossOk && minutesOk && timeOk && untilOk && agreed;

  function schedule(): Schemas["BotSchedule"] {
    const timezone = "Asia/Kolkata";
    if (when === "INTERVAL") return { kind: "INTERVAL", interval_seconds: Number.parseInt(minutes, 10) * 60, timezone };
    if (when === "DAILY") {
      const [hour = "0", minute = "0"] = time.split(":");
      return { kind: "CRON", cron: `${Number.parseInt(minute, 10)} ${Number.parseInt(hour, 10)} * * *`, timezone };
    }
    return { kind: when, timezone };
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const money = { amount: capitalText, currency };
    const tunable = Object.fromEntries(
      choices.flatMap(({ path, values }) => {
        const value = values.find((item) => String(item) === tuned[path]);
        return value === undefined ? [] : [[path, value]];
      }),
    );
    const mandate: Schemas["MandateCreate"] = {
      account_id: account.account_id,
      strategy_version_ids: [version.strategy_version_id],
      instrument_ids: [...instrumentIds],
      mode: "PAPER",
      max_capital: money,
      max_loss: { amount: lossText, currency },
      expires_at: `${until}T23:59:59Z`,
    };
    const bot = {
      name: name.trim(),
      account_id: account.account_id,
      strategy_version_id: version.strategy_version_id,
      instrument_ids: [...instrumentIds],
      schedule: schedule(),
      parameters: { capital: money, ...(Object.keys(tunable).length > 0 ? { tunable } : {}) },
    };
    // The keys belong to this exact bot: after a lost connection the same three steps are asked again.
    const whole = { mandate, bot };
    setUp.mutate(
      { mandate, approve: personal, bot, keys: { propose: propose.keyFor(whole), approve: approve.keyFor(whole), create: create.keyFor(whole) } },
      {
        onSuccess: (made) => router.push(`/bots/${made.bot_id}`),
        onError(error) {
          if (isProblem(error) && error.status < 500) for (const key of [propose, approve, create]) key.reset();
        },
      },
    );
  }

  return (
    <form onSubmit={submit} noValidate className="grid max-w-5xl items-start gap-4 lg:grid-cols-2">
      <Card title="What it does">
        <div className="space-y-4">
          <TextField label="Name" required maxLength={80} value={name} onChange={(event) => setName(event.target.value)} />
          <SelectField
            label="Strategy"
            value={strategy.strategy_id}
            onChange={(event) => {
              setStrategyId(event.target.value);
              setTuned({});
              setCapital(null);
              setLoss(null);
            }}
          >
            {strategies.map((item) => (
              <option key={item.strategy_id} value={item.strategy_id}>
                {item.name}, {versionInForce(item) ? `version ${versionInForce(item)!.version}` : "not approved yet"}
              </option>
            ))}
          </SelectField>
          {approved ? null : (
            <Notice>
              <p>No version of this strategy is approved, so no bot can follow it yet.</p>
              <Link href={`/strategies/${strategy.strategy_id}`} className="font-medium text-accent-text hover:underline">
                Go to its approval
              </Link>
            </Notice>
          )}
          {approved && approved !== newest ? (
            <p className="text-sm">
              It follows version {approved.version}, the approved one in force. Version {newest.version} is newer and is not in force.
            </p>
          ) : null}
          {strategy.summary && version === newest ? <p className="text-sm text-fg-muted">{readableSummary(strategy.summary)}</p> : null}
          <Evidence strategy={strategy} versionId={version.strategy_version_id} />
          {choices.map(({ path, values }) => {
            const own = String(readPath(spec, path) ?? "");
            return (
              <SelectField
                key={path}
                label={parameterName(path).replace(/^./, (letter) => letter.toUpperCase())}
                value={tuned[path] ?? ""}
                onChange={(event) => setTuned({ ...tuned, [path]: event.target.value })}
              >
                <option value="">As in the rules{own ? ` (${own})` : ""}</option>
                {values.map((value) => (
                  <option key={String(value)} value={String(value)}>
                    {String(value)}
                  </option>
                ))}
              </SelectField>
            );
          })}
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">{strategy.kind === "GRID" ? "Instrument" : "Instruments"}</legend>
            {gaps ? (
              <>
                <p className="text-sm text-fg-muted">Choose the same share or coin on two exchanges, for example BTCINR on SIM and on SIM2. With more pairs it compares more ways round.</p>
                <EveryPair currency={account.base_currency} onPick={setPicked} />
              </>
            ) : null}
            {instrumentIds.length > 0 ? (
              <ul className="divide-y divide-line rounded-lg border border-line">
                {instrumentIds.map((id) => (
                  <li key={id} className="flex min-h-11 items-center justify-between gap-3 px-3 text-sm">
                    <InstrumentName id={id} />
                    {weights ? (
                      <span className="num text-fg-muted">{weights[id]}%</span>
                    ) : (
                      <Button size="sm" variant="ghost" onClick={() => setPicked(picked.filter((item) => item !== id))}>
                        Remove
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            ) : null}
            {needsMore || (adding && !maxed) ? (
              <InstrumentPicker
                assetClasses={assetClasses}
                onPick={(id) => {
                  if (!picked.includes(id)) setPicked([...picked, id]);
                  setAdding(false);
                }}
              />
            ) : maxed ? null : (
              <Button size="sm" onClick={() => setAdding(true)}>
                Add another
              </Button>
            )}
          </fieldset>
          <SelectField label="When it looks at the market" value={when} onChange={(event) => setWhen(event.target.value as When)}>
            <option value="CONTINUOUS">All day, every day</option>
            <option value="MARKET_HOURS">Indian market hours, Monday to Friday</option>
            <option value="INTERVAL">Every few minutes</option>
            <option value="DAILY">Once a day</option>
          </SelectField>
          {when === "INTERVAL" ? (
            <TextField
              label="Minutes between looks"
              inputMode="numeric"
              value={minutes}
              error={minutesOk ? undefined : "Enter 1 to 1440."}
              onChange={(event) => setMinutes(event.target.value)}
            />
          ) : null}
          {when === "DAILY" ? (
            <TextField label="Time in India" type="time" value={time} error={timeOk ? undefined : "Enter a time."} onChange={(event) => setTime(event.target.value)} />
          ) : null}
          <p className="text-xs text-fg-muted">
            {gaps ? "It compares the prices at every look. All day means every 15 seconds." : "It decides once on each finished candle, however often it looks."}
          </p>
        </div>
      </Card>
      <Card title="What it may do" aside={<SimulatedBadge />}>
        <div className="space-y-4">
          <TextField
            label={`Money it may use (${currency})`}
            hint="It cannot spend more than this or sell what it did not buy."
            inputMode="decimal"
            value={capital}
            error={capitalOk ? undefined : capitalInside ? "Enter a number above zero." : `This strategy is written for at most ${goal!.capital.amount} ${goal!.capital.currency}.`}
            onChange={(event) => setCapital(event.target.value)}
          />
          <TextField
            label={`Largest loss (${currency})`}
            hint="Once its closed trades have lost this much, it can buy no more. What it still holds can lose further."
            inputMode="decimal"
            value={loss}
            error={lossOk ? undefined : !lossInside ? `This strategy may lose at most ${goal!.max_loss.amount} ${goal!.max_loss.currency}.` : "Enter a number above zero and not more than the money it may use."}
            onChange={(event) => setLoss(event.target.value)}
          />
          <TextField
            label="Last day"
            type="date"
            hint="After this day it buys nothing more and only sells what it holds by its own rules."
            value={until}
            error={untilOk ? undefined : "Choose a day after today, at most a year ahead."}
            onChange={(event) => setUntil(event.target.value)}
          />
          {policy.isSuccess && policy.data === null ? (
            <Notice>
              <p>No risk limits are set for this account, so every order of the bot would be refused.</p>
              <Link href="/risk" className="font-medium text-accent-text hover:underline">
                Set limits on the Risk screen
              </Link>
            </Notice>
          ) : null}
          <CheckboxField
            label={personal ? "I allow this bot to place simulated orders inside these bounds" : "I propose these bounds for approval"}
            hint={
              personal
                ? "It does not ask before each order. You can pause it, stop it or withdraw this at any time."
                : "A workspace administrator or risk officer other than you approves them on the Risk screen. The bot cannot start before that."
            }
            checked={agreed}
            onChange={(event) => setAgreed(event.target.checked)}
          />
          <FormError error={setUp.error} />
          <Button type="submit" variant="primary" className="w-full" busy={setUp.isPending} disabled={!ready}>
            Create the bot
          </Button>
          <p className="text-xs text-fg-muted">
            It is created stopped. You start it on the next page
            {capitalOk ? `, with ${formatMoney({ amount: capitalText, currency })} of simulated money` : ""}.
          </p>
        </div>
      </Card>
      <div className="lg:col-span-2">
        <EvidenceCard key={version.strategy_version_id} strategyId={strategy.strategy_id} versions={[version]} />
      </div>
    </form>
  );
}
