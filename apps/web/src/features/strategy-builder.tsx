"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextAreaField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { useApi, useIdempotencyKey } from "@/lib/api";
import { copy } from "@/lib/copy";
import { isPositiveDecimal, plainDecimal } from "@/lib/format";
import { NO_GOAL, fillIn, goalBody, goalCurrency, goalErrors, goalText, isComplete, isEmpty, readGoal, usualObjective, type GoalText, type Options } from "@/lib/goal";
import { useCreateStrategy, usePreviewStrategy, useStrategyTemplates } from "@/lib/queries";
import { parameterError, parameterText, parameterValue, readTunable, readWeights, readableSummary, writePath, type Spec } from "@/lib/spec";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";
import { StrategyCode } from "./strategy-code";
import { GridSuggestion } from "./grid-suggestion";
import { GoalFields } from "./strategy-goal";

type Template = Schemas["StrategyTemplate"];
type Preview = Schemas["StrategyPreview"];

export function BackToStrategies() {
  return (
    <Link href="/strategies" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
      <ArrowLeft aria-hidden="true" className="size-4" />
      {copy.strategies}
    </Link>
  );
}

export function NewStrategyScreen() {
  const templates = useStrategyTemplates();
  const [chosen, setChosen] = useState<Template | "words" | null>(null);
  return (
    <>
      <BackToStrategies />
      <PageHeader title="New strategy">Start from a template or describe the rules in your own words. Nothing trades until you say so on a later screen.</PageHeader>
      {chosen === null ? (
        templates.isPending ? (
          <Loading rows={6} label="Loading templates" />
        ) : templates.isError ? (
          <Failure error={templates.error} onRetry={() => void templates.refetch()} what="the templates" />
        ) : (
          <ul className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {templates.data.items.map((template) => (
              <li key={template.template_id}>
                <Card title={template.title} className="h-full">
                  <div className="space-y-3 text-sm">
                    <p>{template.description}</p>
                    <Risks risks={template.risks} />
                    <Button onClick={() => setChosen(template)} aria-label={`Use this: ${template.title}`}>
                      Use this
                    </Button>
                  </div>
                </Card>
              </li>
            ))}
            <li>
              <Card title="In your own words" className="h-full">
                <div className="space-y-3 text-sm">
                  <p>Write when to buy and when to sell. You see how it was understood before anything is saved.</p>
                  <Button onClick={() => setChosen("words")}>Describe the rules</Button>
                </div>
              </Card>
            </li>
          </ul>
        )
      ) : (
        <div className="max-w-2xl">
          <Card title={chosen === "words" ? "In your own words" : chosen.title}>
            <NewStrategyForm template={chosen === "words" ? null : chosen} options={templates.data ?? {}} onBack={() => setChosen(null)} />
          </Card>
        </div>
      )}
    </>
  );
}

export function Risks({ risks }: { risks: readonly string[] }) {
  return (
    <div className="rounded-lg bg-warning-soft px-3 py-2 text-warning">
      <p className="flex items-center gap-2 text-xs font-semibold">
        <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
        When it loses money
      </p>
      <ul className="mt-1 list-disc space-y-1 pl-5 text-xs">
        {risks.map((risk) => (
          <li key={risk}>{risk}</li>
        ))}
      </ul>
    </div>
  );
}

function NewStrategyForm({ template, options, onBack }: { template: Template | null; options: Options; onBack: () => void }) {
  const router = useRouter();
  const api = useApi();
  const [name, setName] = useState("");
  const create = useCreateStrategy();
  const { keyFor } = useIdempotencyKey();
  const [freezing, setFreezing] = useState(false);

  function save(preview: Preview) {
    if (!preview.spec || !preview.kind) return;
    const body: Schemas["StrategyCreate"] = { name: name.trim(), kind: preview.kind, spec: preview.spec };
    const key = keyFor(body);
    create.mutate(
      { body, key },
      {
        async onSuccess(strategy) {
          setFreezing(true);
          // A backtest needs a frozen version. If this step fails, the strategy page offers it again.
          await api
            .POST("/v1/strategies/{strategy_id}/versions", {
              params: { path: { strategy_id: strategy.strategy_id }, header: { "Idempotency-Key": `${key}-v1` } },
              body: { spec: preview.spec! },
            })
            .catch(() => undefined);
          router.push(`/strategies/${strategy.strategy_id}`);
        },
      },
    );
  }

  const nameField = <TextField label="Name" required maxLength={80} value={name} onChange={(event) => setName(event.target.value)} />;
  const shared = { options, goalNeeded: true, saving: create.isPending || freezing, saveError: create.error, saveLabel: "Save strategy", canSave: name.trim() !== "", onSave: save, onBack };
  return template ? (
    <SpecForm template={template} initial={template.spec as Spec} {...shared}>
      <Risks risks={template.risks} />
      {nameField}
    </SpecForm>
  ) : (
    <WordsForm {...shared}>{nameField}</WordsForm>
  );
}

interface Saving {
  children?: ReactNode;
  options: Options;
  /** A new strategy says what it is for. One saved before goals existed may still go without. */
  goalNeeded: boolean;
  saving: boolean;
  saveError: unknown;
  saveLabel: string;
  canSave: boolean;
  onSave: (preview: Preview) => void;
  onBack: () => void;
}

function WordsForm({ children, options, goalNeeded, ...saving }: Saving) {
  const [words, setWords] = useState("");
  // Only what was typed is sent. What the text says is shown in the fields left empty, and
  // is forgotten when the text changes.
  const [typed, setTyped] = useState<GoalText>(NO_GOAL);
  const [read, setRead] = useState<Preview["goal"]>(null);
  const preview = usePreviewStrategy();
  const goal = fillIn(typed, read);
  const errors = goalErrors(goal);
  function check(event: FormEvent) {
    event.preventDefault();
    preview.mutate(
      { natural_language: words.trim(), goal: goalBody(typed, goalCurrency(goal, options)) },
      { onSuccess: (answer) => setRead(answer.goal ?? null) },
    );
  }
  function change(next: GoalText) {
    // Amounts belong to their currency: choosing another one states them anew.
    const restated = next.currency !== goal.currency;
    setTyped({
      market: next.market === goal.market ? typed.market : next.market,
      objective: next.objective === goal.objective ? typed.objective : next.objective,
      currency: next.currency === goal.currency ? typed.currency : next.currency,
      capital: next.capital === goal.capital && !restated ? typed.capital : next.capital,
      loss: next.loss === goal.loss && !restated ? typed.loss : next.loss,
    });
    preview.reset();
  }
  return (
    <form onSubmit={check} className="space-y-4" noValidate>
      {children}
      <TextAreaField
        label="The rules"
        hint="For example: Trade Indian shares with a budget of 1,00,000 rupees, lose at most 5,000. Buy when the 20-day average crosses above the 50-day average, sell when it crosses below, stop loss 5%."
        required
        maxLength={4000}
        value={words}
        onChange={(event) => {
          setWords(event.target.value);
          setRead(null);
          preview.reset();
        }}
      />
      <GoalFields
        value={goal}
        options={options}
        hint="Fill in what your text does not say. The rest is read from it."
        onChange={change}
      />
      <CheckAndSave
        preview={preview.data}
        error={preview.error}
        checking={preview.isPending}
        canCheck={words.trim() !== "" && !errors.capital && !errors.loss}
        // What is saved is what the service read back, so that is what has to be whole.
        goalMissing={goalNeeded && !isComplete(goalText(preview.data?.goal))}
        {...saving}
      />
    </form>
  );
}

/** The four values of a grid. A template that offers all of them can have them suggested. */
const GRID_PATHS = ["params.lower", "params.upper", "params.levels", "params.order_amount"] as const;

/** A form drawn from the template's list of editable values. It knows nothing about strategy kinds. */
export function SpecForm({ template, initial, children, options, goalNeeded, ...saving }: Saving & { template: Template; initial: Spec }) {
  const [goal, setGoal] = useState<GoalText>(() => {
    const held = readGoal(initial);
    return held ? goalText(held) : goalNeeded ? { ...NO_GOAL, objective: template.objective ?? usualObjective(template.kind, options) } : NO_GOAL;
  });
  const parameters = template.parameters.filter((parameter) => parameter.path !== "params.weights");
  const [texts, setTexts] = useState(() => Object.fromEntries(parameters.map((parameter) => [parameter.path, parameterText(initial, parameter)])));
  const [weights, setWeights] = useState(() => {
    const given = readWeights(initial);
    // A template's weights name instruments that do not exist: start empty instead.
    return given && initial !== template.spec ? given : given ? {} : null;
  });
  const preview = usePreviewStrategy();
  // A value the starting rules carry may not be left out; one they lack is optional.
  const errorOf = (parameter: Schemas["StrategyParameter"]) =>
    parameterError(parameter, texts[parameter.path] ?? "", parameterText(initial, parameter) !== "" && !parameter.path.startsWith("risk."));
  const weightsOk = weights === null || (Object.keys(weights).length > 0 && Object.values(weights).every((share) => isPositiveDecimal(plainDecimal(share))));
  const goalOk = isComplete(goal) || (!goalNeeded && isEmpty(goal));
  const canCheck = goalOk && weightsOk && parameters.every((parameter) => !errorOf(parameter));
  const tunable = readTunable(initial);
  const market = options.markets?.find((item) => item.market === goal.market);

  function check(event: FormEvent) {
    event.preventDefault();
    if (!canCheck) return;
    let spec = writePath(initial, "goal", undefined); // the form below states it anew
    for (const parameter of parameters) spec = writePath(spec, parameter.path, parameterValue(parameter, texts[parameter.path] ?? ""));
    if (weights) spec = writePath(spec, "params.weights", Object.fromEntries(Object.entries(weights).map(([id, share]) => [id, plainDecimal(share)])));
    preview.mutate({ kind: template.kind, spec, ...(isComplete(goal) ? { goal: goalBody(goal, goalCurrency(goal, options)) } : {}) });
  }

  return (
    <form onSubmit={check} className="space-y-4" noValidate>
      {children}
      <GoalFields
        value={goal}
        options={options}
        onChange={(next) => {
          setGoal(next);
          preview.reset();
        }}
      />
      {weights ? (
        <WeightsField
          weights={weights}
          assetClasses={market?.asset_classes}
          onChange={(next) => {
            setWeights(next);
            preview.reset();
          }}
        />
      ) : null}
      {GRID_PATHS.every((path) => parameters.some((parameter) => parameter.path === path)) ? (
        <GridSuggestion
          // Another market has other instruments: the panel starts again.
          key={goal.market}
          assetClasses={market?.asset_classes}
          money={goal.capital}
          onUse={(grid) => {
            setTexts((current) => ({
              ...current,
              "params.lower": grid.lower,
              "params.upper": grid.upper,
              "params.levels": String(grid.levels),
              "params.order_amount": grid.order_amount,
            }));
            preview.reset();
          }}
        />
      ) : null}
      {parameters.map((parameter) => {
        const shared = {
          label: parameter.value_type === "PERCENT" ? `${parameter.label} (%)` : parameter.label,
          hint: parameter.help,
          value: texts[parameter.path] ?? "",
          onChange: (event: { target: { value: string } }) => {
            const { value } = event.target;
            setTexts((current) => ({ ...current, [parameter.path]: value }));
            preview.reset();
          },
        };
        return parameter.value_type === "CHOICE" ? (
          <SelectField key={parameter.path} {...shared}>
            {(parameter.choices ?? []).map((choice) => (
              <option key={choice} value={choice}>
                {choice}
              </option>
            ))}
          </SelectField>
        ) : (
          <TextField
            key={parameter.path}
            {...shared}
            inputMode={parameter.value_type === "INTEGER" ? "numeric" : "decimal"}
            autoComplete="off"
            error={errorOf(parameter)}
          />
        );
      })}
      {tunable.length > 0 ? (
        <p className="text-xs text-fg-muted">
          A walk-forward test tries several values and keeps the best on past data:{" "}
          {tunable
            .map(({ path, values }) => `${template.parameters.find((parameter) => parameter.path === path)?.label ?? path}: ${values}`)
            .join(". ")}
          .
        </p>
      ) : null}
      <CheckAndSave preview={preview.data} error={preview.error} checking={preview.isPending} canCheck={canCheck} goalMissing={false} {...saving} />
    </form>
  );
}

function WeightsField({
  weights,
  assetClasses,
  onChange,
}: {
  weights: Record<string, string>;
  assetClasses: ReadonlyArray<Schemas["AssetClass"]> | undefined;
  onChange: (weights: Record<string, string>) => void;
}) {
  return (
    <fieldset className="space-y-3 rounded-lg border border-line p-3">
      <legend className="px-1 text-sm font-medium">Target share of each instrument</legend>
      {Object.entries(weights).map(([id, share]) => (
        <div key={id} className="grid grid-cols-[1fr_7rem_auto] items-end gap-3">
          <span className="pb-2 text-sm">
            <InstrumentName id={id} />
          </span>
          <TextField label="Share (%)" inputMode="decimal" value={share} onChange={(event) => onChange({ ...weights, [id]: event.target.value })} />
          <Button
            variant="ghost"
            onClick={() => onChange(Object.fromEntries(Object.entries(weights).filter(([other]) => other !== id)))}
          >
            Remove
          </Button>
        </div>
      ))}
      <InstrumentPicker assetClasses={assetClasses} onPick={(id) => (id in weights ? undefined : onChange({ ...weights, [id]: "" }))} />
      <p className="text-xs text-fg-muted">Whatever is left stays in cash.</p>
    </fieldset>
  );
}

/** The rules read back by the server, and saving, which is offered only for rules it accepted. */
function CheckAndSave({
  preview,
  error,
  checking,
  canCheck,
  goalMissing,
  saving,
  saveError,
  saveLabel,
  canSave,
  onSave,
  onBack,
}: Omit<Saving, "children" | "options" | "goalNeeded"> & {
  preview: Preview | undefined;
  error: unknown;
  checking: boolean;
  canCheck: boolean;
  /** The rules read well, but what they are for is not said in full yet. */
  goalMissing: boolean;
}) {
  return (
    <div className="space-y-4">
      <FormError error={error} />
      {preview ? (
        <div role="status" className="space-y-2 rounded-lg border border-line p-3 text-sm">
          <p className="font-semibold">{preview.valid ? "This is how the rules read" : "These rules cannot be used yet"}</p>
          {preview.summary ? <p>{readableSummary(preview.summary)}</p> : null}
          <StrategyCode code={preview.code} />
          {preview.issues.length > 0 ? (
            <ul className="list-disc space-y-1 pl-5 text-negative">
              {preview.issues.map((issue) => (
                <li key={`${issue.path}:${issue.code}`}>{issue.message}</li>
              ))}
            </ul>
          ) : null}
          {(preview.cautions ?? []).length > 0 ? (
            <div className="rounded-lg bg-warning-soft px-3 py-2 text-warning">
              <p className="font-medium">Look at this before you save</p>
              <ul className="list-disc pl-5">
                {(preview.cautions ?? []).map((caution) => (
                  <li key={caution}>{caution}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {preview.not_understood.length > 0 ? (
            <div className="rounded-lg bg-warning-soft px-3 py-2 text-warning">
              <p className="font-medium">Not understood, so left out</p>
              <ul className="list-disc pl-5">
                {preview.not_understood.map((part) => (
                  <li key={part}>{part}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
      <FormError error={saveError} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onBack} disabled={saving}>
          Back
        </Button>
        {preview?.valid && !goalMissing ? (
          <Button variant="primary" busy={saving} disabled={!canSave} onClick={() => onSave(preview)}>
            {saveLabel}
          </Button>
        ) : (
          <Button type="submit" variant="primary" busy={checking} disabled={!canCheck}>
            Check the rules
          </Button>
        )}
      </div>
      {preview?.valid && goalMissing ? (
        <p className="text-right text-xs text-fg-muted">Fill in what it is for, then check the rules again to save them.</p>
      ) : null}
      {preview?.valid && !goalMissing && !canSave ? <p className="text-right text-xs text-fg-muted">Give it a name to save it.</p> : null}
    </div>
  );
}
