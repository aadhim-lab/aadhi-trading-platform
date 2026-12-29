# 0083. A bot buys what its permission has room for, and a grid never meets itself

Status: Accepted, 29 December 2026

## Context

One bot of each ready-made kind was run over the whole platform beside a test of the same rules
on the same prices. Orders, holdings, cash and fees agreed everywhere. Two kinds stopped without
a fault of their own:

- Risk counts a market purchase at the worst price the account's limits allow, 5 percent above
  the market unless the account says otherwise. A bot whose money equals the capital of its
  permission, and which buys with all of it, was therefore refused every time and stopped after
  five refusals.
- A grid sells one level above where it bought, and that is the price of the next level's
  purchase. When both were due on one candle, risk refused the second, because an account does
  not trade with itself, and the bot stopped.

## Decision

- **Before a purchase goes out, the order manager asks risk for its preview** and makes the
  purchase as small as the permission's capital needs. Risk is asked because only risk knows all
  it counts: everything the account holds in the permission's instruments and in contracts on
  them, every open order, and the account's own price limit. The answer can only make a purchase
  smaller or leave it out. The order is then decided by risk like any other, and the limit
  itself is unchanged.
- **No room is not a fault.** Then nothing is bought, the bot says so and goes on. It does not
  count towards the five refusals. When risk does not answer the preview, nothing is bought in
  that pass.
- **A purchase that would meet a sale the account has waiting is left out** with a note, also
  when a person placed that sale. A sale that risk refuses still counts and can stop the bot.
- **A grid places no purchase at or above the lowest price it is selling at**, and takes one out
  that is waiting there. The sale waits until that has left the market. The shown code and the
  description say the same as the rules that run.
- **A sale whose price the market has long passed goes out at the lowest price risk takes.** The
  preview names that price. It still trades at once, at the market's price. With its old price
  risk refused it as too far from the market, on every candle. Any other sale keeps its price. In an
  account that allows less than half a percent it rests at about the market's price instead.
- **Size and price are settled once.** They are stored with the plan before the order's record is
  written, so a pass that is cut off repeats exactly the same order and does not ask again. Asked
  again, risk could count the order's own reservation against it.
- **The version of the test engine is 1.4.0**, because a grid's result can differ. Stored
  results stay as they are and name the version they came from.

## Consequences

- A bot with all the money of its permission holds about 5 percent less than its test did, and
  the entry of that pass says why. Whoever wants the same size gives the permission more capital
  than the bot.
- A grid strategy that was approved on 1.3.0 runs with the new rule without a new test. That is
  accepted because the rule only leaves purchases out.
- Every purchase and every sale with a limit price costs risk one more question.
- The price can still move between the preview and the order. A purchase is sized half a percent
  below the room for that; if the price moves further, risk refuses it as before.
