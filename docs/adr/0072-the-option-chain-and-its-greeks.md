# 0072. The option chain and its Greeks come from the formula that makes the prices

Status: Accepted, 28 December 2026

## Context

Record 0046 lists simulated options and prices them with one formula (Black-Scholes, in
`aadhi_data.synthetic.pricing`, now `aadhi_sdk.contract_prices`). Requirement V3-02.04 asks for option chains, Greeks and
implied volatility. A person choosing a strike needs to see every strike of one expiry side
by side, and what each option does when the underlying price, time or volatility moves.
Nothing is tradable yet; this is reading only.

## Decision

1. **One read gives the chain**: `getOptionChain` on the underlying instrument, for one
   expiry day (the nearest that is still open when none is given). Each row is a strike with
   its call and its put: quote, intrinsic value, time value, Greeks and implied volatility.
   The answer also states the underlying's price, the expiry, the rate and volatility the
   formula used, and `simulated`.
2. **The Greeks are the derivatives of the pricing formula itself**, in exact decimals to
   six places, not a second model. A property test compares each with the formula moved a
   little, so what is shown as a Greek is what the served prices do.
3. **Units are the ones a person reads.** Delta and gamma are per 1 of the underlying's
   price. Theta is per calendar day. Vega is per percentage point of volatility. Implied
   volatility is a yearly fraction. All are per unit of the underlying; the screen multiplies
   by the contract multiplier when it shows an amount.
4. **Implied volatility is stated for what it is.** On the simulated exchange it is the
   volatility the price was made with, the same for every strike and expiry. It is not
   solved back from a traded price, because there is no other market to learn from.
5. **A figure that cannot be worked out is null.** At expiry there are no Greeks. A contract
   on an underlying with a scheduled corporate action is not priced (record 0046), so it has
   none either. Nothing is guessed.

6. **Time value keeps its sign.** It is the price less the intrinsic value. A European put
   deep in the money is worth less than its strike less the price, because the strike is
   paid only at expiry, so its time value is below zero and is shown so.

## What is not modelled

- A volatility that differs by strike or expiry (smile, term structure).
- Dividends before expiry and early exercise: the options are European and cash settled.
- Rho. The rate is an assumed constant.
- Greeks for a real exchange's options. They would come with that exchange's own prices.

- Stale prices. The chain takes its quotes from the feed itself, without the quality monitor
  that `getQuotes` goes through, so it can differ from it while a quote is held back. That is
  acceptable for generated prices only. Before a real exchange's options are served, each leg
  must pass the monitor and carry its own stale mark.

## Consequences

The risk part can read delta from the same function when it needs a position's exposure, and
the screens for part 5 have one read to draw a chain from. The Greeks describe the simulated
price only. They are not advice and say nothing about what an option will be worth.
